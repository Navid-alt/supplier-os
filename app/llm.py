"""LLM provider client — thin, OpenAI-compatible, observable.

Every call writes an llm_call row (tokens, latency, success) and archives
the full request payload to the raw store, so cost and behaviour are
visible in our own database from call one. The model never sees a byte
that isn't logged.

Provider quirks discovered while qualifying kimi-k3 (2026-07-20):
  - temperature is locked to 1 (sending any other value is a 400) — so we
    send none. Run-to-run variance is therefore real and gets MEASURED
    (eval --repeat), never assumed away.
  - it is a reasoning model: internal reasoning consumes output tokens
    before the visible answer, so max_tokens must be generous or the
    answer truncates.
  - JSON often arrives wrapped in markdown fences — stripped defensively;
    the Pydantic schema behind it is the hard gate.

Recorded provider (demo box): LLM_PROVIDER=recorded answers each call
with the response recorded from a LIVE run of the same request — keyed
by (task, model, prompt pack version, sha256 of the exact messages), so
a changed prompt pack, a changed input or a different model is a miss.
A miss FAILS the call loudly (RecordingMissing, a failed llm_call row):
it never falls back to live and never fabricates an answer. Recordings
are written by a live run with LLM_RECORD_TO set. The llm_call rows of
a replay carry provider 'recorded', and evals.run refuses to score one
— a replay of recordings is never a model score.

Rate limits (the provider counts reservations and bursts): with
LLM_RECORD_REUSE a recording session answers from recordings it
already holds and calls live only for misses, so a re-run after a
throttled call pays for the missing answers alone; with
LLM_MIN_INTERVAL_SECONDS every live call waits for one shared slot in
Redis (one call at a time across processes, then a quiet gap). Both
default off. A refused call logs the provider's own reason (error
body + Retry-After) on its llm_call row.

A recording holds the exact request outside the raw store with no
inquiry id, so no retention scrub or Art.-17 purge can reach it: it is
written ONLY for data that is no person's data — calls without an
inquiry and demo inquiries with synthetic senders, on a non-customer
box (app.demobox.recording_refusal). Anything else is refused, loudly,
without failing the (already paid) live call.
"""

import hashlib
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models import LlmCall, PromptVersion

logger = logging.getLogger(__name__)

RECORDED = "recorded"


class LlmNotConfigured(Exception):
    pass


class LlmCallFailed(Exception):
    pass


class RecordingMissing(LlmCallFailed):
    """LLM_PROVIDER=recorded and no recording answers this exact request."""


@dataclass
class LlmResponse:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int
    llm_call_id: uuid.UUID | None


def is_recorded() -> bool:
    return settings.llm_provider.strip().lower() == RECORDED


def configured() -> bool:
    """Can chat() be called at all — for the workers that stay dormant
    without a provider (reply classification)."""
    if is_recorded():
        return bool(settings.llm_recordings_dir and settings.llm_model)
    return bool(settings.llm_endpoint and settings.llm_api_key
                and settings.llm_model)


def messages_sha256(messages: list[dict]) -> str:
    """The recording key's content part: the EXACT request messages
    (system prompt included), canonical JSON."""
    canonical = json.dumps(messages, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _segment(value) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(value)) or "_"


def recording_path(root: str | Path, task: str, model: str,
                   pack_version: int | None, sha256: str) -> Path:
    version = (f"v{pack_version}" if pack_version is not None
               else "unversioned")
    return (Path(root) / _segment(task) / _segment(model) / version
            / f"{sha256}.json")


def _pack_version(session: Session, prompt_version_id) -> int | None:
    if prompt_version_id is None:
        return None
    row = session.get(PromptVersion, prompt_version_id)
    return row.version if row is not None else None


def replays_recordings() -> bool:
    """Can an answer come from a recording instead of the model? The
    recorded provider, or a recording session reusing its recordings.
    evals.run refuses both: neither is a model score."""
    return is_recorded() or bool(settings.llm_record_to
                                 and settings.llm_record_reuse)


def _load_recording(task, model, pack_version, sha256,
                    root=None) -> dict:
    path = recording_path(root or settings.llm_recordings_dir, task,
                          model, pack_version, sha256)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        message = (f"Keine Aufzeichnung für task={task} model={model} "
                   f"pack={pack_version} sha256={sha256} unter "
                   f"{settings.llm_recordings_dir} — LLM_PROVIDER=recorded "
                   f"fällt nie auf live zurück")
        logger.warning("llm: %s", message)
        raise RecordingMissing(message) from None
    except (OSError, ValueError) as exc:
        raise RecordingMissing(f"Aufzeichnung {path} unlesbar: {exc}") \
            from exc
    if (data.get("messages_sha256") != sha256 or data.get("task") != task
            or data.get("model") != model
            or data.get("prompt_version") != pack_version
            or not isinstance(data.get("response_text"), str)):
        raise RecordingMissing(
            f"Aufzeichnung {path} passt nicht zur Anfrage (Schlüssel "
            f"abweichend oder ohne Antwort)")
    return data


def _write_recording(task, model, pack_version, sha256, messages,
                     response: "LlmResponse") -> None:
    """LLM_RECORD_TO: keep this live answer as a recording. A failure to
    write never fails the (already paid) live call — it is reported, and
    the replay will miss loudly."""
    path = recording_path(settings.llm_record_to, task, model,
                          pack_version, sha256)
    record = {"task": task, "model": model, "prompt_version": pack_version,
              "messages_sha256": sha256,
              "recorded_at": datetime.now(timezone.utc).isoformat(
                  timespec="seconds"),
              "response_text": response.text,
              "input_tokens": response.input_tokens,
              "output_tokens": response.output_tokens,
              "latency_ms": response.latency_ms,
              "messages": messages}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("llm: Aufzeichnung nach %s fehlgeschlagen: %s", path, exc)


def _reusable_recording(task, model, pack_version, sha256):
    """LLM_RECORD_REUSE: the recording of this exact request under
    LLM_RECORD_TO, or None (a miss, or an unreadable/mismatched file,
    is filled by a live call that overwrites it)."""
    path = recording_path(settings.llm_record_to, task, model,
                          pack_version, sha256)
    if not path.exists():
        return None
    try:
        return _load_recording(task, model, pack_version, sha256,
                               root=settings.llm_record_to)
    except RecordingMissing:
        return None


PACE_KEY = "llm:live-call-slot"
PACE_MAX_WAIT_S = 120        # never hold a job hostage (job timeout 600 s)
PACE_LOCK_TTL_MS = 240_000   # > the 180 s request timeout: a crashed
                             # holder frees the slot by itself


def _pace_redis():
    from redis import Redis
    return Redis.from_url(settings.redis_url, socket_timeout=5)


def _pace_acquire():
    """LLM_MIN_INTERVAL_SECONDS > 0: wait for the shared live-call slot
    (one call at a time across processes; the previous holder keeps it
    for the quiet gap after its call). Best effort: Redis trouble or a
    slot still busy after PACE_MAX_WAIT_S never blocks the call."""
    if settings.llm_min_interval_seconds <= 0:
        return None
    token = uuid.uuid4().hex
    try:
        conn = _pace_redis()
        deadline = time.monotonic() + PACE_MAX_WAIT_S
        while not conn.set(PACE_KEY, token, nx=True,
                           px=PACE_LOCK_TTL_MS):
            if time.monotonic() >= deadline:
                logger.warning(
                    "llm: pacing slot still busy after %ss, calling anyway",
                    PACE_MAX_WAIT_S,
                )
                return None
            time.sleep(1)
        return conn, token
    except Exception as exc:
        logger.warning("llm: pacing unavailable (%s), calling unpaced", exc)
        return None


def _pace_release(slot) -> None:
    """Keep the slot for the quiet gap after this call, then let it
    expire — the next caller starts LLM_MIN_INTERVAL_SECONDS after
    this one ENDED."""
    if slot is None:
        return
    conn, token = slot
    try:
        held = conn.get(PACE_KEY)
        if held in (token, token.encode()):
            gap_ms = max(1, int(settings.llm_min_interval_seconds * 1000))
            conn.set(PACE_KEY, token, xx=True, px=gap_ms)
    except Exception:
        pass  # the slot's own TTL frees it


def _provider_reason(exc) -> str:
    """The provider's own words on a refused call (a 429 says whether
    it is the account's rate limit, a quota or an overloaded engine)."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return ""
    try:
        body = " ".join((exc.response.text or "").split())[:500]
        retry_after = exc.response.headers.get("retry-after")
    except Exception:
        return ""
    reason = f" | provider: {body}" if body else ""
    if retry_after:
        reason += f" | retry-after: {retry_after}"
    return reason


def _archive_request(payload: dict) -> str | None:
    try:
        from app import rawstore
        base = rawstore.root() / "llm"
        base.mkdir(parents=True, exist_ok=True)
        path = base / f"{uuid.uuid4().hex}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                        encoding="utf-8")
        return rawstore.relativize(path)
    except OSError:
        return None  # archiving must never block the call itself


def chat(
    session: Session,
    *,
    task: str,
    messages: list[dict],
    model: str | None = None,
    inquiry_id=None,
    prompt_version_id=None,
    max_tokens: int | None = None,
) -> LlmResponse:
    """One chat completion, fully logged. The llm_call row is committed by
    the caller's transaction; on transport/API errors a failed row is
    recorded and LlmCallFailed raised (RQ's retry policy owns retries).
    max_tokens: a task-specific cap (the provider's rate limit counts the
    reservation, not the use); default = the global generous budget."""
    recorded = is_recorded()
    if recorded:
        if not settings.llm_recordings_dir:
            raise LlmNotConfigured(
                "LLM_PROVIDER=recorded needs LLM_RECORDINGS_DIR in .env")
    elif not (settings.llm_endpoint and settings.llm_api_key):
        raise LlmNotConfigured("LLM_ENDPOINT / LLM_API_KEY missing in .env")
    model = model or settings.llm_model
    if not model:
        raise LlmNotConfigured("LLM_MODEL missing in .env")

    payload = {"model": model,
               "max_tokens": max_tokens or settings.llm_max_output_tokens,
               "messages": messages}
    request_uri = _archive_request(payload)
    record = LlmCall(task=task, inquiry_id=inquiry_id,
                     prompt_version_id=prompt_version_id,
                     request_uri=request_uri,
                     provider=(RECORDED if recorded
                               else (settings.llm_provider.strip() or None)))
    pack_version = _pack_version(session, prompt_version_id)
    sha256 = messages_sha256(messages)
    # reuse only where recording is allowed at all (demo data, no
    # customer box): a customer request never meets a recording
    reused = None
    if (not recorded and settings.llm_record_to
            and settings.llm_record_reuse
            and _recording_refusal(session, inquiry_id) is None):
        reused = _reusable_recording(task, model, pack_version, sha256)
        if reused is not None:
            record.provider = RECORDED
    started = time.monotonic()
    try:
        if recorded or reused is not None:
            recording = (reused if reused is not None else
                         _load_recording(task, model, pack_version, sha256))
            latency_ms = int((time.monotonic() - started) * 1000)
            text = recording["response_text"]
            usage = {"prompt_tokens": recording.get("input_tokens"),
                     "completion_tokens": recording.get("output_tokens")}
        else:
            slot = _pace_acquire()
            started = time.monotonic()   # latency = the call, not the wait
            try:
                response = httpx.post(
                    settings.llm_endpoint.rstrip("/") + "/chat/completions",
                    headers={"Authorization":
                             f"Bearer {settings.llm_api_key}"},
                    json=payload, timeout=180)
            finally:
                _pace_release(slot)
            latency_ms = int((time.monotonic() - started) * 1000)
            response.raise_for_status()
            data = response.json()
            text = data["choices"][0]["message"]["content"] or ""
            usage = data.get("usage") or {}
        record.response_text = text
        record.input_tokens = usage.get("prompt_tokens")
        record.output_tokens = usage.get("completion_tokens")
        record.latency_ms = latency_ms
        record.success = True
        session.add(record)
        session.flush()
        # the archived request lives or dies with this row: a caller
        # transaction that rolls back must not leave the customer text
        # behind with no row pointing at it (app.rawstore)
        from app import rawstore
        rawstore.discard_unless_committed(session, request_uri)
        result = LlmResponse(text, record.input_tokens, record.output_tokens,
                             latency_ms, record.id)
    except Exception as e:
        record.latency_ms = int((time.monotonic() - started) * 1000)
        record.success = False
        record.error = f"{type(e).__name__}: {e}{_provider_reason(e)}"[:2000]
        # OWN session, not the caller's: this exception propagates and
        # the caller's transaction rolls back — a failed row flushed
        # into it vanished with the rollback. That contradicted "every
        # call logged" twice over: the failure was invisible in the
        # llm_call registry, and the archived request payload (which
        # can carry customer text) became an orphan no redaction job
        # would ever find. Observability of failures must not depend
        # on the failing transaction surviving.
        try:
            from app.db import SessionLocal
            own = SessionLocal()
            try:
                own.add(record)
                own.commit()
            finally:
                own.close()
        except Exception as audit_exc:
            # the DB being down must not mask the original error
            logger.warning(
                "llm: failed to persist failure audit row for task=%s: %s",
                task, audit_exc,
            )
        if isinstance(e, RecordingMissing):
            raise
        raise LlmCallFailed(record.error) from e
    if not recorded and reused is None and settings.llm_record_to:
        refusal = _recording_refusal(session, inquiry_id)
        if refusal:
            logger.warning(
                "llm: LLM_RECORD_TO — keine Aufzeichnung für task=%s (%s): "
                "Aufzeichnungen erreicht keine Löschung, sie nehmen nur "
                "Demo-Daten auf",
                task, refusal,
            )
        else:
            _write_recording(task, model, pack_version, sha256, messages,
                             result)
    return result


def mark_invalid(session: Session, llm_call_id, error) -> None:
    """The transport succeeded but the answer failed its schema gate: the
    row chat() flushed into the caller's (still open) transaction must
    not read success=True. Every task's gate calls this before raising;
    the caller then COMMITS before re-raising, so the failed call stays
    visible in the llm_call registry (invalid output = failed call) — a
    rollback used to take the row, its tokens and its response with it,
    and an RQ retry paid again with no trace of the first answer."""
    record = session.get(LlmCall, llm_call_id) if llm_call_id else None
    if record is None:
        return
    record.success = False
    record.error = f"invalid output: {error}"[:2000]
    session.flush()


def gated(session: Session, response: LlmResponse, parse, invalid):
    """parse(response.text) under the schema gate: an `invalid` exception
    marks the call failed (mark_invalid) and propagates."""
    try:
        return parse(response.text)
    except invalid as e:
        mark_invalid(session, response.llm_call_id, e)
        raise


def _recording_refusal(session, inquiry_id) -> str | None:
    """Fails CLOSED: a check that cannot run refuses the recording."""
    try:
        from app.demobox import recording_refusal
        return recording_refusal(session, inquiry_id)
    except Exception as exc:
        return f"Prüfung fehlgeschlagen: {type(exc).__name__}"

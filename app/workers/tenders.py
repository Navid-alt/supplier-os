"""Daily tender-radar chain job. Runs on its own 'tenders' queue, served
by its own worker container (docker-compose.yml: worker-tenders), and
re-arms itself for the next day — same self-perpetuating pattern as the
weekly KPI snapshot, hardened after review:

  - the re-arm happens in a FINALLY, so a failing poll never kills the
    chain; the failure itself still propagates and lands in the failed
    registry (/ops/queues) — chain alive AND failure visible
  - the shared scheduled-registry guard (chain_already_armed) prevents
    duplicate chains (RQ retries re-run the whole function; without the
    guard every retry would arm another tomorrow-job)
  - job timeout 3600s: a capped kerndaten pass is minutes, but the
    default 600s would kill a slow day. It used to ride the intake queue
    on the one shared worker: the first live start on the demo box held
    an approved clarification mail for the poll's whole run. Pipeline
    workers never listen on 'tenders'.

Stages: poll -> collect -> eforms -> assess -> reassess -> reminders,
each contained. reassess re-evaluates every OPEN procedure against
today (deadline, verdict, expiry) so a stored verdict never outlives its
deadline by more than a day; reminders emits the bid arc's due deadline
events (T6-D4 — events only, never mail).

Only re-arms while tender_sources is configured: unsetting the config
lets the chain die out on its own.
"""

import logging
from datetime import datetime, timedelta, timezone

from app.config import settings

logger = logging.getLogger(__name__)

TENDER_JOB_TIMEOUT = 3600
CHAIN_QUEUE = "tenders"   # own worker (docker-compose.yml: worker-tenders)
CHAIN_FUNC = "tender_poll_job"


def _already_armed() -> bool:
    from app.workers.queue import chain_already_armed
    return chain_already_armed(CHAIN_FUNC, queue=CHAIN_QUEUE)


def _rearm():
    if not settings.tender_source_list:
        return
    from app.workers.queue import rearm_if_not_already_armed
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).replace(
        hour=5, minute=30, second=0, microsecond=0)
    # check=_already_armed (looked up at call time) keeps the guard
    # patchable in tests and identical to start_chain's
    rearm_if_not_already_armed(CHAIN_QUEUE, tender_poll_job, tomorrow,
                               job_timeout=TENDER_JOB_TIMEOUT,
                               check=_already_armed)


def _queued_or_running() -> bool:
    """A chain job already waiting in the queue or executing right now —
    the scheduled-registry guard alone misses a job started minutes ago
    and not yet re-armed."""
    from app.workers.queue import chain_queued_or_running
    return chain_queued_or_running(CHAIN_FUNC, queue=CHAIN_QUEUE)


def start_chain() -> dict:
    """Idempotent starter for ops tooling (scripts/start_chains.py,
    scripts/start_tender_radar.py): runs the chain NOW unless it is
    dormant (TENDER_SOURCES empty) or already alive (scheduled, queued or
    running). Returns {"status": "started"|"already_armed"|"dormant",
    "job_id": ...}."""
    if not settings.tender_source_list:
        return {"status": "dormant", "job_id": None,
                "hint": "TENDER_SOURCES ist leer — Radar bewusst ruhend"}
    if _already_armed() or _queued_or_running():
        return {"status": "already_armed", "job_id": None}
    from app.workers.queue import enqueue
    # the re-armed jobs' timeout: the 600s queue default would kill
    # exactly the run most likely to be long (the first one)
    job = enqueue(CHAIN_QUEUE, tender_poll_job,
                  job_timeout=TENDER_JOB_TIMEOUT)
    return {"status": "started", "job_id": job.id}


def tender_poll_job():
    """Daily chain: poll -> document links + eForms XML -> deterministic
    criteria + verdicts -> re-assessment of open procedures -> bid-arc
    reminders -> evidence-library expiry summary (read-only, log lines
    only; quiet on a quiet day). Each stage contained: a stage failure is printed and
    re-raised at the END so earlier stages' work commits and the job
    still lands in the failed registry. The LLM criteria split
    (scripts.tender_assess --llm) stays an OPERATOR action — the chain
    never spends eval-gated LLM calls silently."""
    from app.db import session_scope
    from app.tenders.poll import poll
    stats: dict = {}
    errors: list[str] = []
    try:
        try:
            stats["poll"] = poll()
        except Exception as exc:
            errors.append(f"poll: {exc}")
        with session_scope() as session:
            from app.tenders.assess import reassess_open, run_criteria
            from app.tenders.documents import collect_eforms, collect_links
            from app.tenders.profile import load_profile
            from app.tenders.reminders import emit_reminders
            for name, stage in (("collect", collect_links),
                                ("eforms", collect_eforms)):
                try:
                    stats[name] = stage(session, limit=50)
                except Exception as exc:
                    session.rollback()
                    errors.append(f"{name}: {exc}")
            profile = load_profile()
            for name, stage in (
                    ("assess", lambda: run_criteria(session, limit=200)),
                    ("reassess", lambda: reassess_open(session, profile)),
                    ("reminders", lambda: emit_reminders(session,
                                                         profile))):
                try:
                    stats[name] = stage()
                    session.commit()
                except Exception as exc:
                    session.rollback()
                    errors.append(f"{name}: {exc}")
                    continue
                # the harvest's per-notice failures keep their printed-only
                # behavior (unchanged here); the two daily stages escalate
                failed = stats[name].get("failed") \
                    if name != "assess" else 0
                if failed:
                    # per-procedure containment committed the rest; the
                    # failures still reach the failed registry
                    errors.append(f"{name}: {failed} procedure(s) failed "
                                  f"(others committed)")
            # read-only: which Nachweise expired / expire soon / are not
            # yet valid — current rows only, no commit, [] when quiet
            try:
                from app.tenders.evidence_status import (
                    expiring_summary,
                    summary_lines,
                )
                lines = summary_lines(expiring_summary(session))
                for line in lines:
                    logger.warning("%s", line)
                stats["evidence"] = {"warnings": len(lines)}
            except Exception as exc:
                session.rollback()
                errors.append(f"evidence: {exc}")
        logger.info("tender radar: %s", stats)
        if errors:
            raise RuntimeError(
                "tender chain finished with stage errors — "
                + " · ".join(errors) + f" — stats: {stats}")
        return stats
    finally:
        _rearm()

"""Recorded LLM provider (demo box): LLM_RECORD_TO keeps live answers,
LLM_PROVIDER=recorded replays them keyed by (task, model, pack version,
sha256 of the exact messages). A miss fails loudly — never live, never
fabricated — and leaves a failed llm_call row; replayed rows say
provider 'recorded'. evals.run refuses to score a recorded run, the
prompt gate is unaffected, and no production default selects it."""

import json
import pathlib
import subprocess
import sys
import uuid

import pytest
from sqlalchemy import select, text

import app.llm as llm_mod
from app.config import Settings, settings
from app.extraction import extract
from app.models import LlmCall

ROOT = pathlib.Path(__file__).resolve().parent.parent

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

db = pytest.mark.skipif(not DB, reason="no database reachable")

MODEL_OUTPUT = json.dumps({
    "references_previous": False,
    "positions": [{
        "line_no": 1, "quantity": "4 Stk", "product_family": "kugelhahn",
        "source_text": "4 Kugelhähne DN25 PN40",
        "specs": {"dn": "DN25", "pn": "PN40"},
        "confidence": {"dn": 0.97, "pn": 0.96}}],
    "lieferadresse": None})


class FakeResponse:
    def __init__(self, content):
        self._content = content

    def raise_for_status(self):
        pass

    def json(self):
        return {"choices": [{"message": {"content": self._content}}],
                "usage": {"prompt_tokens": 321, "completion_tokens": 55}}


@pytest.fixture()
def live(tmp_path, monkeypatch):
    calls = []

    def post(url, headers=None, json=None, timeout=None):
        calls.append(json)
        return FakeResponse(MODEL_OUTPUT)

    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path / "raw"))
    monkeypatch.setattr(settings, "llm_provider", "kimi")
    monkeypatch.setattr(settings, "llm_endpoint", "http://llm.invalid")
    monkeypatch.setattr(settings, "llm_api_key", "k")
    monkeypatch.setattr(settings, "llm_model", "kimi-k3")
    monkeypatch.setattr(settings, "llm_record_to", str(tmp_path / "rec"))
    monkeypatch.setattr(settings, "llm_recordings_dir", "")
    monkeypatch.setattr(llm_mod.httpx, "post", post)
    return calls


def switch_to_recorded(monkeypatch, tmp_path):
    def no_network(*a, **k):
        raise AssertionError("the recorded provider must never call live")
    monkeypatch.setattr(settings, "llm_provider", "recorded")
    monkeypatch.setattr(settings, "llm_endpoint", "")
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "llm_record_to", "")
    monkeypatch.setattr(settings, "llm_recordings_dir", str(tmp_path / "rec"))
    monkeypatch.setattr(llm_mod.httpx, "post", no_network)


@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


# ------------------------------------------------------------ unit

def test_key_is_sensitive_to_every_part():
    messages = [{"role": "system", "content": "A"},
                {"role": "user", "content": "4 Kugelhähne"}]
    sha = llm_mod.messages_sha256(messages)
    assert sha == llm_mod.messages_sha256(json.loads(json.dumps(messages)))
    assert sha != llm_mod.messages_sha256(
        [{"role": "system", "content": "A"},
         {"role": "user", "content": "4 Kugelhähne "}])
    base = llm_mod.recording_path("r", "extract", "kimi-k3", 4, sha)
    assert base == pathlib.Path("r/extract/kimi-k3/v4") / f"{sha}.json"
    assert base != llm_mod.recording_path("r", "extract", "kimi-k3", 3, sha)
    assert base != llm_mod.recording_path("r", "extract", "other", 4, sha)
    assert base != llm_mod.recording_path("r", "classify", "kimi-k3", 4, sha)
    # a model name can never climb out of the recordings directory
    odd = llm_mod.recording_path("r", "extract", "../../x", 4, sha)
    assert ".." not in odd.parts


def test_production_never_defaults_to_the_recorded_provider():
    assert Settings.model_fields["llm_provider"].default == ""
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "\nLLM_PROVIDER=\n" in example
    for compose in ROOT.glob("docker-compose*.yml"):
        assert "recorded" not in compose.read_text(encoding="utf-8")


def test_configured_follows_the_provider(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "recorded")
    monkeypatch.setattr(settings, "llm_endpoint", "")
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "llm_model", "kimi-k3")
    monkeypatch.setattr(settings, "llm_recordings_dir", "")
    assert not llm_mod.configured()
    monkeypatch.setattr(settings, "llm_recordings_dir", "demo/rec")
    assert llm_mod.configured()


def test_recorded_provider_without_directory_is_not_configured(
        monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "recorded")
    monkeypatch.setattr(settings, "llm_recordings_dir", "")
    with pytest.raises(llm_mod.LlmNotConfigured):
        llm_mod.chat(None, task="extract",
                     messages=[{"role": "user", "content": "x"}],
                     model="kimi-k3")


# ------------------------------------------------------------ DB

@db
def test_live_run_records_and_replay_answers_identically(
        live, session, tmp_path, monkeypatch):
    first = extract(session, "4 Kugelhähne DN25 PN40", prompt_version=4)
    assert len(live) == 1
    (recording,) = (tmp_path / "rec").rglob("*.json")
    assert recording.parent.parent.name == "kimi-k3"
    assert recording.parent.name == "v4"
    stored = json.loads(recording.read_text(encoding="utf-8"))
    assert stored["response_text"] == MODEL_OUTPUT
    assert stored["messages_sha256"] == recording.stem
    live_row = session.execute(select(LlmCall).where(
        LlmCall.response_text == MODEL_OUTPUT)
        .order_by(LlmCall.created_at.desc())).scalars().first()
    assert live_row.provider == "kimi"

    switch_to_recorded(monkeypatch, tmp_path)
    replay = extract(session, "4 Kugelhähne DN25 PN40", prompt_version=4)
    assert replay == first
    row = session.execute(select(LlmCall).where(
        LlmCall.provider == "recorded",
        LlmCall.response_text == MODEL_OUTPUT)).scalars().first()
    assert row.success and row.input_tokens == 321


@db
def test_a_miss_fails_loudly_and_is_logged(live, session, tmp_path,
                                           monkeypatch):
    extract(session, "4 Kugelhähne DN25 PN40", prompt_version=4)
    session.commit()                  # the pack row exists for the FK
    switch_to_recorded(monkeypatch, tmp_path)
    marker = uuid.uuid4().hex
    with pytest.raises(llm_mod.RecordingMissing) as exc:
        extract(session, f"7 Kugelhähne DN50 {marker}", prompt_version=4)
    assert "Keine Aufzeichnung" in str(exc.value)
    assert isinstance(exc.value, llm_mod.LlmCallFailed)
    session.rollback()
    failed = session.execute(select(LlmCall).where(
        LlmCall.provider == "recorded", LlmCall.success.is_(False))
        .order_by(LlmCall.created_at.desc())).scalars().first()
    assert failed is not None and "Keine Aufzeichnung" in failed.error

    # another pack version is another key: a miss too
    with pytest.raises(llm_mod.RecordingMissing):
        extract(session, "4 Kugelhähne DN25 PN40", prompt_version=3)


@db
def test_a_tampered_recording_is_refused(live, session, tmp_path,
                                         monkeypatch):
    extract(session, "4 Kugelhähne DN25 PN40", prompt_version=4)
    (recording,) = (tmp_path / "rec").rglob("*.json")
    data = json.loads(recording.read_text(encoding="utf-8"))
    data["model"] = "some-other-model"
    recording.write_text(json.dumps(data), encoding="utf-8")
    switch_to_recorded(monkeypatch, tmp_path)
    with pytest.raises(llm_mod.RecordingMissing):
        extract(session, "4 Kugelhähne DN25 PN40", prompt_version=4)


# ------------------------------------------------ recording privacy

def _inquiry(session, sender, *, envelope=None, diagnostic=False):
    from app.models import DiagnosticBatch, InboundMessage
    from app.state_machine import create_inquiry
    inquiry = create_inquiry(session, actor="worker:test",
                             sender_email=sender)
    if envelope is not None:
        session.add(InboundMessage(inquiry_id=inquiry.id,
                                   sender_email=envelope, body_text="x"))
    if diagnostic:
        batch = DiagnosticBatch(name=f"rec-{uuid.uuid4().hex[:10]}")
        session.add(batch)
        session.flush()
        inquiry.diagnostic_batch_id = batch.id
    session.flush()
    return inquiry


@pytest.fixture()
def demo_box(monkeypatch):
    monkeypatch.setattr(settings, "base_url", "http://localhost:8000")
    monkeypatch.setattr(settings, "shadow_mode", False)


@db
def test_a_customer_inquiry_is_never_recorded(live, session, tmp_path,
                                              demo_box, caplog):
    """Review find: a recording holds the whole customer mail outside
    the raw store with no inquiry id — the Art.-17 purge reported
    success while the mail survived in it. Customer content is never
    recorded; the paid live call itself still succeeds."""
    marker = uuid.uuid4().hex
    real = _inquiry(session, "huber@gmx.at")
    with caplog.at_level("WARNING"):
        result = extract(session, f"Herr Huber, Tel. 0664 {marker}: 4 "
                         f"Kugelhähne DN25 PN40", prompt_version=4,
                         inquiry_id=real.id)
    assert result.positions and len(live) == 1
    assert not (tmp_path / "rec").exists()
    assert "keine Aufzeichnung" in caplog.text
    row = session.execute(select(LlmCall).where(
        LlmCall.inquiry_id == real.id)).scalars().one()
    assert row.success and row.response_text == MODEL_OUTPUT

    # no sender at all (phone capture), a real envelope behind a
    # synthetic inquiry sender, a Diagnose sample with anonymized
    # senders: all real people's data
    for inquiry in (
            _inquiry(session, None),
            _inquiry(session, "a@kunde.example", envelope="chef@firma.at"),
            _inquiry(session, "a@kunde.example", diagnostic=True)):
        extract(session, f"4 Kugelhähne DN25 {marker}", prompt_version=4,
                inquiry_id=inquiry.id)
    assert not (tmp_path / "rec").exists()


@db
def test_demo_inquiries_and_inquiry_less_calls_are_recorded(
        live, session, tmp_path, demo_box):
    demo = _inquiry(session, "p.steiner@steiner-haustechnik.example.at",
                    envelope="p.steiner@steiner-haustechnik.example.at")
    extract(session, "4 Kugelhähne DN25 PN40", prompt_version=4,
            inquiry_id=demo.id)
    assert len(list((tmp_path / "rec").rglob("*.json"))) == 1


@db
def test_a_customer_box_records_nothing(live, session, tmp_path,
                                        monkeypatch):
    monkeypatch.setattr(settings, "base_url", "https://angebote.firma.at")
    extract(session, "4 Kugelhähne DN25 PN40", prompt_version=4)
    monkeypatch.setattr(settings, "base_url", "http://localhost:8000")
    monkeypatch.setattr(settings, "shadow_mode", True)
    extract(session, "4 Kugelhähne DN25 PN40", prompt_version=4)
    assert not (tmp_path / "rec").exists()


@db
def test_the_request_archive_goes_with_a_rolled_back_row(live, session,
                                                         demo_box):
    """The archived request (the customer text) is written before the
    caller's commit: a caller that rolls back loses the llm_call row, and
    the archive must not stay behind with no row pointing at it."""
    from app import rawstore
    marker = uuid.uuid4().hex
    extract(session, f"4 Kugelhähne {marker}", prompt_version=4)
    row = session.execute(select(LlmCall).where(
        LlmCall.response_text == MODEL_OUTPUT)
        .order_by(LlmCall.created_at.desc())).scalars().first()
    archive = rawstore.resolve(row.request_uri)
    assert marker in archive.read_text(encoding="utf-8")
    session.rollback()
    assert not archive.exists()


def test_a_failing_check_refuses_the_recording(monkeypatch):
    import app.demobox as demobox

    def broken(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(demobox, "recording_refusal", broken)
    assert "fehlgeschlagen" in llm_mod._recording_refusal(None, None)


# ------------------------------------------------------------ evals

def test_eval_runner_refuses_the_recorded_provider(monkeypatch):
    from evals import run as eval_run
    before = eval_run.SCORES_PATH.read_bytes()
    monkeypatch.setattr(settings, "llm_provider", "recorded")
    for argv in (["extract", "--model", "kimi-k3", "--prompt-version", "4"],
                 ["classify", "--model", "kimi-k3", "--prompt-version", "1"],
                 ["draft", "--model", "kimi-k3", "--prompt-version", "1"],
                 ["tender_extract", "--model", "kimi-k3",
                  "--prompt-version", "3"],
                 ["tender_draft", "--model", "kimi-k3",
                  "--prompt-version", "1"]):
        with pytest.raises(SystemExit) as exc:
            eval_run.main(argv)
        assert "recorded" in str(exc.value.code)
    with pytest.raises(RuntimeError):
        eval_run.update_scores_json("extract", "kimi-k3", 4, uuid.uuid4(),
                                    {}, mode="live")
    assert eval_run.SCORES_PATH.read_bytes() == before
    # deterministic engines and self-tests call no model: not refused
    assert not eval_run.calls_model("gap_check", None)
    assert not eval_run.calls_model("match", None)
    assert not eval_run.calls_model("extract", "golden")


def test_prompt_gate_is_unaffected_by_the_recorded_provider():
    import os
    env = {**os.environ, "LLM_PROVIDER": "recorded",
           "LLM_RECORDINGS_DIR": "demo/recordings"}
    result = subprocess.run(
        [sys.executable, "scripts/check_prompt_evals.py"], cwd=ROOT,
        env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pass" in result.stdout

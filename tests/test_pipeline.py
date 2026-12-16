"""Pipeline chain guards: received -> parsing -> extracting -> gap_check
with a STUBBED model (the live model is qualified by the eval runner, not
the test suite — tests must be free and deterministic). Verifies canonical
storage, ambiguity-as-candidates, unparsed flagging, and duplicate Layer 3.
Auto-skips without a database."""

import uuid
from email.message import EmailMessage

import pytest
from sqlalchemy import select, text

import app.workers.extraction as extraction_worker
from app.config import settings
from app.extraction import ExtractedPosition, ExtractionResult
from app.intake import ingest_eml
from app.models import InquiryEvent, Position
from app.workers.parsing import parse_inquiry

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def stub_extract(result: ExtractionResult, monkeypatch):
    def fake(session, text_, *, model=None, prompt_version=None,
             inquiry_id=None):
        return result
    monkeypatch.setattr(extraction_worker, "extract", fake)


def make_inquiry(session, body, sender=None):
    msg = EmailMessage()
    msg["From"] = sender or f"e@{uuid.uuid4().hex[:8]}-chain.example"
    msg["Subject"] = "Anfrage"
    msg["Message-ID"] = f"<{uuid.uuid4()}@chain.example>"
    msg.set_content(body)
    result = ingest_eml(session, msg.as_bytes())
    session.commit()
    return result.inquiry_id


RESULT = ExtractionResult(
    references_previous=False,
    positions=[ExtractedPosition(
        line_no=1, quantity="12 Stück", product_family="absperrklappe",
        source_text="12 Absperrklappen DN65 PN16, V4A, bis KW 32",
        specs={"dn": "DN65", "pn": "PN16", "werkstoff": "V4A",
               "liefertermin": "bis KW 32"},
        confidence={"dn": 0.98, "pn": 0.97, "werkstoff": 0.95,
                    "liefertermin": 0.9},
    )],
)


def run_chain(session, inquiry_id, monkeypatch, result=RESULT):
    stub_extract(result, monkeypatch)
    # call the worker functions directly — queue transport is not under test
    monkeypatch.setattr("app.workers.parsing.SessionLocal", SessionLocal)
    import app.workers.parsing as pw
    monkeypatch.setattr(pw, "enqueue", lambda *a, **k: None, raising=False)
    # parse_inquiry enqueues via local import; patch queue enqueue instead
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    parse_inquiry(str(inquiry_id))
    extraction_worker.extract_inquiry(str(inquiry_id))


def test_chain_reaches_gap_check_with_canonical_positions(env, monkeypatch):
    iid = make_inquiry(env, "12 Absperrklappen DN65 PN16, V4A, bis KW 32")
    run_chain(env, iid, monkeypatch)

    events = env.execute(
        select(InquiryEvent).where(InquiryEvent.inquiry_id == iid)
        .order_by(InquiryEvent.created_at)).scalars().all()
    # received->parsing->extracting commit in ONE transaction: on a coarse
    # host clock (Windows) two of them can share created_at — the pipeline
    # order breaks the tie, never the heap order
    order = ["received", "parsing", "extracting", "gap_check"]
    events = sorted(events, key=lambda e: (e.created_at,
                                           order.index(e.to_state)))
    states = [(e.from_state, e.to_state, e.actor) for e in events]
    assert states == [
        (None, "received", "worker:intake"),
        ("received", "parsing", "worker:parsing"),
        ("parsing", "extracting", "worker:parsing"),
        ("extracting", "gap_check", "worker:extraction"),
    ]

    (pos,) = env.execute(select(Position).where(
        Position.inquiry_id == iid)).scalars().all()
    assert pos.specs["dn"] == 65                       # canonical int
    assert pos.specs["pn"] == 16
    assert pos.specs["werkstoff"] == ["1.4404", "1.4408"]   # candidate set
    assert pos.specs["liefertermin"] == ["2026-08-03", "2026-08-09"] or \
        len(pos.specs["liefertermin"]) == 2            # KW 32 of ref year
    assert float(pos.quantity) == 12 and pos.unit == "Stk"
    assert pos.free_text.startswith("12 Absperrklappen")
    assert pos.confidence["dn"] == 0.98


def test_unparsed_field_is_flagged_not_dropped_silently(env, monkeypatch):
    iid = make_inquiry(env, "Kugelhahn Class 150 bitte anbieten")
    bad = ExtractionResult(positions=[ExtractedPosition(
        line_no=1, quantity="5 Stk", product_family="kugelhahn",
        specs={"pn": "Class 150", "dn": "DN25"},
        confidence={"pn": 0.9, "dn": 0.95})])
    run_chain(env, iid, monkeypatch, result=bad)

    (pos,) = env.execute(select(Position).where(
        Position.inquiry_id == iid)).scalars().all()
    assert "pn" not in pos.specs and pos.specs["dn"] == 25
    gap_event = env.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.to_state == "gap_check")).scalars().one()
    assert gap_event.detail["unparsed_fields"] == [
        {"line_no": 1, "field": "pn", "verbatim": "Class 150"}]


def test_layer3_flags_identical_position_sets(env, monkeypatch):
    domain = f"{uuid.uuid4().hex[:8]}-l3.example"
    first = make_inquiry(env, "12 Klappen DN65", sender=f"a@{domain}")
    run_chain(env, first, monkeypatch)
    second = make_inquiry(env, "Nochmal die Klappen bitte",
                          sender=f"b@{domain}")
    run_chain(env, second, monkeypatch)

    gap_event = env.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == second,
        InquiryEvent.to_state == "gap_check")).scalars().one()
    assert gap_event.detail["duplicate_suspects_l3"] == [str(first)]
    # and the flag is evidence, not suppression: both inquiries exist
    assert env.execute(select(Position).where(
        Position.inquiry_id == second)).scalars().all()


def _l3(env, iid):
    return env.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.to_state == "gap_check")).scalars().one().detail.get(
            "duplicate_suspects_l3")


@pytest.mark.parametrize("kind", ["freemail", "internal"])
def test_layer3_compares_freemail_and_internal_senders_by_address(
        env, monkeypatch, kind):
    """Layer 3 scoped by sender DOMAIN: every gmx.at customer (and every
    colleague) asking for the same two valves became a 'duplicate' of
    each other. Intake's same-sender semantics apply: exact address for
    freemail and internal senders, the domain only for companies."""
    if kind == "freemail":
        domain = "gmx.at"
    else:
        domain = f"{uuid.uuid4().hex[:8]}-intern.example"
        monkeypatch.setattr(settings, "internal_domains", domain)
    alice = f"alice-{uuid.uuid4().hex[:8]}@{domain}"
    bob = f"bob-{uuid.uuid4().hex[:8]}@{domain}"
    first = make_inquiry(env, "12 Klappen DN65", sender=alice)
    run_chain(env, first, monkeypatch)
    stranger = make_inquiry(env, "12 Klappen DN65", sender=bob)
    run_chain(env, stranger, monkeypatch)
    assert not _l3(env, stranger)              # another person, same domain
    again = make_inquiry(env, "Nochmal die Klappen", sender=alice)
    run_chain(env, again, monkeypatch)
    assert _l3(env, again) == [str(first)]     # the same person: suspect


def test_parsed_attachment_refs_resolve_via_rawstore(tmp_path, monkeypatch):
    """parsing writes parsed_uri as a RELATIVE raw-store ref (S7e); reading
    it back with a bare Path() resolved against the CWD instead — in the
    worker container (cwd /code, store /data/raw) every inquiry with a
    parsed attachment died in extraction with FileNotFoundError."""
    from types import SimpleNamespace

    from app import rawstore
    from app.workers.extraction import _message_part

    store = tmp_path / "store"
    (store / "attachments").mkdir(parents=True)
    (store / "attachments" / "a1.txt").write_text("DN50 PN16 Inhalt",
                                                  encoding="utf-8")
    monkeypatch.setattr(rawstore, "root", lambda: store)
    elsewhere = tmp_path / "cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)  # the container-vs-store split

    message = SimpleNamespace(
        subject="Anfrage", body_text="siehe Anhang",
        attachments=[{"name": "lv.txt", "parsed_uri": "attachments/a1.txt"}])
    text = _message_part(message, first=True)
    assert "DN50 PN16 Inhalt" in text


def test_reply_attachments_are_parsed_before_reextraction(tmp_path,
                                                          monkeypatch):
    """Clarification replies re-enter at EXTRACTING directly — no parsing
    stage runs for them. The reply's attachment (the customer's actual
    answer: 'die Mengen stehen im angehängten LV') was silently dropped
    while re-extraction REPLACED every position from the remaining text."""
    from datetime import datetime, timezone

    from app import rawstore
    from app.config import settings as cfg
    from app.models import InboundMessage
    from app.state_machine import create_inquiry
    from app.workers.extraction import _assemble_conversation, _parse_late_attachments

    monkeypatch.setattr(cfg, "raw_store_path", str(tmp_path))
    raw_dir = tmp_path / "attachments"
    raw_dir.mkdir(parents=True)
    # the realistic shape: the customer answers with an Excel LV
    from openpyxl import Workbook
    workbook = Workbook()
    workbook.active.append(["Pos 1", "25 Stk", "Kugelhahn DN25 PN40 1.4408"])
    stored = raw_dir / "reply-answer.xlsx"
    workbook.save(stored)

    session = SessionLocal()
    try:
        inquiry = create_inquiry(session, actor="worker:t",
                                 sender_email="reply-att@probe.example")
        session.add(InboundMessage(
            inquiry_id=inquiry.id, message_id_header="<reply-att-1@probe>",
            subject="AW: Rückfrage", body_text="Anbei die Antwort.",
            received_at=datetime.now(timezone.utc),
            attachments=[{"name": "antwort.xlsx",
                          "mime": ("application/vnd.openxmlformats-"
                                   "officedocument.spreadsheetml.sheet"),
                          "uri": rawstore.relativize(stored)}]))
        session.flush()

        parsed = _parse_late_attachments(session, inquiry)
        assert parsed == 1
        text = _assemble_conversation(session, inquiry)
        assert "Kugelhahn DN25" in text          # the answer reached the LLM
        assert "NICHT lesbar" not in text
        session.rollback()
    finally:
        session.close()


def test_unreadable_attachment_is_stated_never_silent(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from app.config import settings as cfg
    from app.models import InboundMessage
    from app.state_machine import create_inquiry
    from app.workers.extraction import _assemble_conversation

    monkeypatch.setattr(cfg, "raw_store_path", str(tmp_path))
    session = SessionLocal()
    try:
        inquiry = create_inquiry(session, actor="worker:t",
                                 sender_email="failed-att@probe.example")
        session.add(InboundMessage(
            inquiry_id=inquiry.id, message_id_header="<failed-att-1@probe>",
            subject="Anfrage", body_text="Siehe Anhang.",
            received_at=datetime.now(timezone.utc),
            attachments=[
                {"name": "lv.pdf", "mime": "application/pdf",
                 "parse_status": "failed"},
                {"name": "logo.png", "mime": "image/png",
                 "parse_status": "unsupported"},   # benign: stays quiet
            ]))
        session.flush()
        text = _assemble_conversation(session, inquiry)
        assert "Anhang NICHT lesbar: lv.pdf" in text
        assert "logo.png" not in text
        session.rollback()
    finally:
        session.close()


def test_failed_llm_call_row_survives_the_callers_rollback(monkeypatch):
    """The failed llm_call row was flushed into the caller's transaction
    — which the propagating exception then rolled back. The failure was
    invisible in the registry and the archived request payload (customer
    text) became an orphan no redaction job would find."""
    import httpx as _httpx
    from sqlalchemy import select as _select

    from app import llm as llm_mod
    from app.config import settings as cfg
    from app.models import LlmCall

    monkeypatch.setattr(cfg, "llm_endpoint", "http://llm.invalid")
    monkeypatch.setattr(cfg, "llm_api_key", "k")
    monkeypatch.setattr(cfg, "llm_model", "test-model")

    def refuse(*a, **k):
        raise _httpx.ConnectError("connection refused")

    monkeypatch.setattr(llm_mod.httpx, "post", refuse)

    caller = SessionLocal()
    try:
        with pytest.raises(llm_mod.LlmCallFailed):
            llm_mod.chat(caller, task="extract",
                         messages=[{"role": "user", "content": "x"}])
        caller.rollback()   # the caller's transaction dies, as in the worker
    finally:
        caller.close()

    check = SessionLocal()
    try:
        row = check.execute(
            _select(LlmCall).where(LlmCall.task == "extract",
                                   LlmCall.success.is_(False))
            .order_by(LlmCall.created_at.desc())).scalars().first()
        assert row is not None
        assert "ConnectError" in row.error
    finally:
        check.close()


def test_zero_positions_parks_instead_of_riding_to_an_empty_quote():
    """An extraction that found NOTHING is not 'clean': it used to pass
    gap_check with 0 gaps and produce an empty quote in in_review that
    looked like a finished draft. Now it parks for a human, with both
    legal exits (reply -> re-extract, reject) available."""
    from sqlalchemy import select as _select

    from app.models import Inquiry, InquiryEvent
    from app.state_machine import S, create_inquiry, transition
    from app.workers.gap_check import run_gap_check

    session = SessionLocal()
    try:
        inquiry = create_inquiry(session, actor="worker:t",
                                 sender_email="empty@probe.example")
        for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
            transition(session, inquiry, to, actor="worker:t")
        session.commit()
        iid = str(inquiry.id)
    finally:
        session.close()

    run_gap_check(iid)

    session = SessionLocal()
    try:
        inquiry = session.get(Inquiry, uuid.UUID(iid))
        assert inquiry.status == "awaiting_clarification"
        event = session.execute(_select(InquiryEvent).where(
            InquiryEvent.inquiry_id == inquiry.id,
            InquiryEvent.to_state == "awaiting_clarification")
        ).scalars().one()
        assert event.detail == {"no_positions": True}
    finally:
        session.close()


def test_missing_raw_file_fails_one_attachment_not_the_job(tmp_path,
                                                           monkeypatch):
    """The raw-file READ sat outside the per-attachment containment: one
    missing file failed the whole parsing job and blocked the inquiry."""
    from types import SimpleNamespace

    from app.config import settings as cfg
    from app.workers.parsing import _parse_and_store

    monkeypatch.setattr(cfg, "raw_store_path", str(tmp_path))
    good = tmp_path / "attachments" / "ok.txt"
    good.parent.mkdir(parents=True)
    good.write_bytes(b"plain")

    message = SimpleNamespace(attachments=[
        {"name": "weg.pdf", "mime": "application/pdf",
         "uri": "attachments/nicht-da.pdf"},
        {"name": "ok.txt", "mime": "text/plain", "uri": "attachments/ok.txt"},
    ])
    updated = _parse_and_store(message)
    assert updated[0]["parse_status"] == "failed"
    assert "FileNotFoundError" in updated[0]["parse_error"]
    assert updated[1]["parse_status"] in ("unsupported", "parsed")


def test_parsed_text_of_a_failed_job_is_not_left_behind(tmp_path,
                                                        monkeypatch):
    """The parsed attachment text is customer content written before the
    job's commit: a parsing/extraction job that fails or loses a race
    used to leave it on disk with no row pointing at it (outside every
    DSGVO purge). It now goes with the rolled-back transaction."""
    from app.config import settings as cfg
    from app.models import InboundMessage
    from app.state_machine import create_inquiry
    from app.workers.parsing import _parse_and_store

    monkeypatch.setattr(cfg, "raw_store_path", str(tmp_path))
    source = tmp_path / "att" / "liste.txt"
    source.parent.mkdir(parents=True)
    source.write_text("20 Kugelhähne DN25, Herr Huber", encoding="utf-8")
    session = SessionLocal()
    try:
        inquiry = create_inquiry(session, actor="worker:test",
                                 sender_email="p@parse.example")
        message = InboundMessage(
            inquiry_id=inquiry.id, sender_email="p@parse.example",
            attachments=[{"name": "liste.txt", "mime": "text/plain",
                          "uri": "att/liste.txt"}])
        session.add(message)
        session.flush()
        (entry,) = _parse_and_store(message)
        assert entry["parse_status"] == "parsed"
        parsed = tmp_path / entry["parsed_uri"]
        assert parsed.exists()
        session.rollback()                 # the job failed after parsing
        assert not parsed.exists()
        assert source.exists()             # not the job's file to delete
    finally:
        session.close()


def _model_answers(monkeypatch, answer):
    """A reachable provider whose answer is `answer` (transport OK)."""
    from app import llm as llm_mod
    from app.config import settings as cfg
    for name, value in (("llm_endpoint", "http://llm.invalid"),
                        ("llm_api_key", "k"), ("llm_model", "kimi-k3"),
                        ("llm_provider", ""), ("llm_record_to", "")):
        monkeypatch.setattr(cfg, name, value)
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": answer}}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20}}

    def post(*a, **k):
        calls.append(k.get("json"))
        return Response()

    monkeypatch.setattr(llm_mod.httpx, "post", post)
    return calls


def _calls_of(iid, task):
    from app.models import LlmCall
    check = SessionLocal()
    try:
        return [(c.success, c.error, c.request_uri) for c in check.execute(
            select(LlmCall).where(LlmCall.inquiry_id == uuid.UUID(str(iid)),
                                  LlmCall.task == task)).scalars()]
    finally:
        check.close()


def _stage_inquiry(session, stages, positions=()):
    from app.models import InboundMessage
    from app.state_machine import create_inquiry, transition
    inquiry = create_inquiry(
        session, actor="worker:t",
        sender_email=f"k@{uuid.uuid4().hex[:8]}-invalid.example")
    for to in stages:
        transition(session, inquiry, to, actor="worker:t")
    session.add(InboundMessage(
        inquiry_id=inquiry.id, channel="email",
        sender_email=inquiry.sender_email, subject="Anfrage",
        body_text="5 Klappen DN65 PN16",
        message_id_header=f"<{uuid.uuid4()}@kunde.example>"))
    for row in positions:
        session.add(Position(inquiry_id=inquiry.id, **row))
    session.commit()
    return str(inquiry.id)


def test_schema_invalid_extraction_is_a_visible_failed_call(env,
                                                            monkeypatch):
    """The gate failed AFTER chat() flushed a success=True row into the
    job's session, and the job's rollback took it: no registry entry,
    tokens and response gone, and each RQ retry paid again unseen. The
    row is marked failed and committed before the job fails — one per
    attempt."""
    from app import rawstore
    from app.extraction import ExtractionInvalid
    from app.state_machine import S
    iid = _stage_inquiry(env, (S.PARSING, S.EXTRACTING))
    calls = _model_answers(monkeypatch, '{"references_previous": false, '
                           '"positions": [], "farbe": "rot"}')
    for attempt in (1, 2):
        with pytest.raises(ExtractionInvalid):
            extraction_worker.extract_inquiry(iid)
        rows = _calls_of(iid, "extract")
        assert len(rows) == len(calls) == attempt
        assert all(ok is False and error.startswith("invalid output")
                   for ok, error, _ in rows)
        assert all(rawstore.resolve(uri).exists() for _, _, uri in rows)


def test_schema_invalid_clarification_draft_is_a_visible_failed_call(
        env, monkeypatch):
    from app.drafting import DraftInvalid
    from app.state_machine import S
    from app.workers.gap_check import run_gap_check
    iid = _stage_inquiry(
        env, (S.PARSING, S.EXTRACTING, S.GAP_CHECK),
        positions=[dict(line_no=1, quantity=5, unit="Stk",
                        product_family="absperrklappe",
                        free_text="5 Klappen DN65", specs={"dn": 65},
                        confidence={"dn": 0.97})])
    _model_answers(monkeypatch, "das ist kein JSON")
    with pytest.raises(DraftInvalid):
        run_gap_check(iid)
    ((ok, error, _),) = _calls_of(iid, "draft")
    assert ok is False and error.startswith("invalid output")


def test_every_task_gate_marks_an_invalid_answer_failed(env, monkeypatch):
    """extract, draft, tender_draft and tender_extract left an unusable
    answer at success=True (only classify marked it): a caller that
    commits the row for observability recorded a failed call as a good
    one."""
    from app.drafting import DraftInvalid, draft_from_context
    from app.extraction import ExtractionInvalid, extract
    from app.models import LlmCall
    from app.tenders.llm_draft import DraftInvalid as TenderDraftInvalid
    from app.tenders.llm_draft import draft_tender_text
    from app.tenders.llm_extract import CriteriaInvalid, extract_criteria
    _model_answers(monkeypatch, "kein JSON")
    cases = (
        ("extract", lambda s: extract(s, "5 Klappen DN65"),
         ExtractionInvalid),
        ("draft", lambda s: draft_from_context(s, {"fragen": []}),
         DraftInvalid),
        ("tender_draft", lambda s: draft_tender_text(s, {"verfahren": "x"}),
         TenderDraftInvalid),
        ("tender_extract", lambda s: extract_criteria(s, "ISO 9001"),
         CriteriaInvalid),
    )
    for task, call, invalid in cases:
        session = SessionLocal()
        try:
            with pytest.raises(invalid):
                call(session)
            row = session.execute(
                select(LlmCall).where(LlmCall.task == task)
                .order_by(LlmCall.created_at.desc())).scalars().first()
            assert row.success is False, task
            assert row.error.startswith("invalid output"), task
        finally:
            session.rollback()
            session.close()


def test_article_line_without_family_is_asked_for_menge_not_quantity(
        env, monkeypatch):
    """A position identified by article number whose family is outside
    the matrix (the normal case for ARI/KSB articles) is asked for its
    quantity. The worker handed the plain matrix to the draft context,
    whose family lookup failed and fell back to the raw key: the model
    was asked to write a German mail asking for 'quantity'."""
    import json as _json

    import app.drafting as drafting
    from app.llm import LlmResponse
    from app.state_machine import S
    from app.workers.gap_check import run_gap_check
    iid = _stage_inquiry(
        env, (S.PARSING, S.EXTRACTING, S.GAP_CHECK),
        positions=[dict(line_no=1, quantity=None, unit=None,
                        product_family=None,
                        free_text="Art.-Nr. AK-25-16-14408 bitte anbieten",
                        specs={}, confidence={})])
    seen = []

    def chat(session, **kw):
        seen.append(_json.loads(kw["messages"][1]["content"]))
        return LlmResponse('{"subject": "s", "body": "b"}', 1, 1, 1, None)

    monkeypatch.setattr(settings, "llm_model", "kimi-k3")
    monkeypatch.setattr(drafting, "chat", chat)
    run_gap_check(iid)
    (context,) = seen
    assert context["fragen"] == [{"position": 1, "art": "fehlend",
                                  "frage_nach": "Menge"}]

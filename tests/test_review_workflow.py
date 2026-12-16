"""Reviewer workflow guarantees (M6/M7): loss reasons are required and
pinned by the database, dead quotes surface as 'Ergebnis fehlt', a
reviewer can send an inquiry back to the customer with questions (human
edge, normal approve/send path, round cap), the D3/D20 touches are
INTERNAL and at-most-once, the reviewer sees the structured gap list and
parked reasons, and archived attachments stream safely. DB-backed;
auto-skips without one."""

import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import pytest
import sqlalchemy
from fastapi.testclient import TestClient
from sqlalchemy import select, text

import app.mailer as mailer_mod
from app.auth import SESSION_COOKIE, make_session_token
from app.config import settings
from app.drafting import DraftResult
from app.followups import (
    CUSTOMER_TEMPLATES,
    EDGES,
    INTERNAL_KINDS,
    cadence_plan,
    worklist,
)
from app.intake import ingest_eml
from app.main import app
from app.models import (
    FOLLOWUP_STATUSES,
    Clarification,
    FollowUp,
    InboundMessage,
    Inquiry,
    InquiryEvent,
    OutboundMessage,
    Position,
    Quote,
    ReviewerNote,
)
from app.review import ReviewError, append_questions, request_clarification
from app.state_machine import HumanRequired, S, create_inquiry, transition
from app.workers.followup import (
    UnresolvedSend,
    draft_followup_job,
    send_followup_job,
)
from app.workers.matching import run_matching
from app.workers.pricing import run_pricing

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

db = pytest.mark.skipif(not DB, reason="no database reachable")

REVIEWER = "chef@example.com"
MANAGER = "vertriebsleitung@example.com"


class FakeSMTP:
    sent = []

    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): pass
    def login(self, *a): pass
    def send_message(self, msg): FakeSMTP.sent.append(msg)


@pytest.fixture()
def enqueued(monkeypatch):
    calls = []
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue",
                        lambda stage, func, *a, **k: calls.append(
                            (stage, func.__name__, a)))
    monkeypatch.setattr(q, "enqueue_at", lambda *a, **k: None)
    return calls


@pytest.fixture()
def client(tmp_path, monkeypatch, enqueued):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(settings, "escalation_email", "")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []
    c = TestClient(app)
    c.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
    return c


@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def reviewed_inquiry(session, specs=None, confidence=None, family=None,
                     quantity=5, uncertain=None):
    inq = create_inquiry(
        session, actor="worker:test",
        sender_email=f"r@{uuid.uuid4().hex[:8]}-wf.example")
    for to, actor in ((S.PARSING, "worker:test"),
                      (S.EXTRACTING, "worker:test"),
                      (S.GAP_CHECK, "worker:extraction"),
                      (S.MATCHING, "worker:test")):
        transition(session, inq, to, actor=actor)
    session.add(InboundMessage(
        inquiry_id=inq.id, channel="email", sender_email=inq.sender_email,
        subject="Anfrage Klappen", body_text="5 Klappen DN65 PN16 GGG40",
        message_id_header=f"<{uuid.uuid4()}@kunde.example>",
        received_at=datetime.now(timezone.utc) - timedelta(minutes=5)))
    session.add(Position(
        inquiry_id=inq.id, line_no=1, quantity=quantity, unit="Stk",
        product_family=family or "absperrklappe",
        free_text="5 Klappen DN65 PN16 GGG40",
        specs=specs or {"dn": 65, "pn": 16, "werkstoff": "GGG40",
                        "anschluss": "wafer"},
        confidence=confidence or {"dn": 0.97}, uncertain=uncertain))
    session.commit()
    run_matching(str(inq.id))
    run_pricing(str(inq.id))
    return inq.id


def sent_inquiry(client, session):
    iid = reviewed_inquiry(session)
    assert client.post(f"/inquiries/{iid}/approve").status_code == 200
    return iid


def touches_of(session, iid):
    session.expire_all()
    quote_ids = [q.id for q in session.execute(select(Quote).where(
        Quote.inquiry_id == iid)).scalars()]
    return session.execute(
        select(FollowUp).where(FollowUp.quote_id.in_(quote_ids))
        .order_by(FollowUp.touch_no)).scalars().all()


def touch(session, iid, kind, nth=0):
    return [f for f in touches_of(session, iid) if f.kind == kind][nth]


# ================================================================ R1

@db
def test_lost_requires_a_reason_and_stores_it(client, session):
    iid = sent_inquiry(client, session)
    url = f"/inquiries/{iid}/outcome"
    assert client.post(url, json={"outcome": "lost"}).status_code == 422
    assert client.post(url, json={"outcome": "lost",
                                  "loss_reason": "zu teuer"}
                       ).status_code == 422
    assert client.post(url, json={"outcome": "won",
                                  "loss_reason": "preis"}).status_code == 422
    session.expire_all()
    assert session.get(Inquiry, iid).status == "sent"   # nothing moved

    r = client.post(url, json={"outcome": "lost", "loss_reason": "preis",
                               "note": "Mitbewerber 8 % günstiger"})
    assert r.status_code == 200 and r.json()["status"] == "lost"
    session.expire_all()
    (quote,) = session.execute(select(Quote).where(
        Quote.inquiry_id == iid)).scalars().all()
    assert quote.status == "lost" and quote.loss_reason == "preis"
    event = session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.to_state == "lost")).scalar_one()
    assert event.actor == REVIEWER
    # the note is a scrubbable row; the append-only event only points
    note = session.get(ReviewerNote, uuid.UUID(event.detail["note_id"]))
    assert event.detail == {"loss_reason": "preis",
                            "note_id": str(note.id)}
    assert (note.kind, note.actor, note.text, note.inquiry_id) == (
        "outcome", REVIEWER, "Mitbewerber 8 % günstiger", iid)
    assert all(f.status == "cancelled" for f in touches_of(session, iid))


@db
def test_loss_reason_vocabulary_is_a_database_constraint(session):
    iid = reviewed_inquiry(session)
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        session.execute(text("UPDATE quote SET loss_reason = 'egal' "
                             "WHERE inquiry_id = :i"), {"i": str(iid)})
        session.flush()


@db
def test_outcome_on_an_unsent_or_unknown_inquiry_is_a_client_error(
        client, session):
    iid = reviewed_inquiry(session)                       # in_review
    assert client.post(f"/inquiries/{iid}/outcome",
                       json={"outcome": "won"}).status_code == 409
    assert client.post(f"/inquiries/{uuid.uuid4()}/outcome",
                       json={"outcome": "won"}).status_code == 404


def _exhaust_chain(session, iid, statuses=("done", "sent", "sent", "due")):
    for followup, status in zip(touches_of(session, iid), statuses, strict=False):
        followup.status = status
    session.commit()


def _missing(listing, iid):
    return [i for i in listing["outcome_missing"]
            if i["inquiry_id"] == str(iid)]


@db
def test_dead_quote_surfaces_as_outcome_missing(client, session,
                                                monkeypatch):
    monkeypatch.setattr(settings, "outcome_grace_days", 10)
    iid = sent_inquiry(client, session)
    last_due = max(f.due_at for f in touches_of(session, iid))

    # chain still alive -> never 'Ergebnis fehlt', however late
    assert not _missing(worklist(session, now=last_due + timedelta(days=60)),
                        iid)

    _exhaust_chain(session, iid)
    assert not _missing(worklist(session, now=last_due + timedelta(days=9)),
                        iid)
    (item,) = _missing(worklist(session, now=last_due + timedelta(days=11)),
                       iid)
    assert item["suggested_reason"] == "keine_antwort"
    assert item["customer_replied"] is False

    # the customer wrote after the quote: no 'keine_antwort' suggestion
    session.add(InboundMessage(
        inquiry_id=iid, channel="email", subject="Rückfrage",
        body_text="Geht auch DN80?", received_at=datetime.now(timezone.utc)))
    session.commit()
    (item,) = _missing(worklist(session, now=last_due + timedelta(days=11)),
                       iid)
    assert item["suggested_reason"] is None and item["customer_replied"]

    # the human confirms -> gone
    assert client.post(f"/inquiries/{iid}/outcome", json={
        "outcome": "lost", "loss_reason": "keine_antwort"}
    ).status_code == 200
    assert not _missing(worklist(session, now=last_due + timedelta(days=11)),
                        iid)


@db
def test_worklist_endpoint_and_inbox_badges(client, session):
    iid = sent_inquiry(client, session)
    reminder = touch(session, iid, "reminder")
    draft_followup_job(str(reminder.id))          # fires the D3 item
    listing = client.get("/followups/worklist").json()
    (item,) = [i for i in listing["followups_due"]
               if i["inquiry_id"] == str(iid)]
    assert item["kind"] == "reminder" and item["status"] == "due"
    row = next(r for r in client.get("/inquiries?limit=200").json()
               if r["id"] == str(iid))
    assert row["badges"]["followup_due"] is True
    assert row["badges"]["outcome_missing"] is False
    assert TestClient(app).get("/followups/worklist").status_code == 401


# ================================================================ R2

@db
def test_reviewer_clarification_round_end_to_end(client, session,
                                                 enqueued, monkeypatch):
    import app.workers.review_drafting as job_mod
    from app.workers.drafting import send_clarification_job

    iid = reviewed_inquiry(session)
    enqueued.clear()                         # matching queued pricing
    r = client.post(f"/inquiries/{iid}/request-clarification", json={
        "fields": [{"line_no": 1, "field": "werkstoff"},
                   {"line_no": 1, "field": "medium"}],
        "questions": ["Wird ein Abnahmeprüfzeugnis 3.1 benötigt?"],
        "note": "Kunde meint vermutlich Edelstahl"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["round"] == 1 and body["drafting"] is True
    assert [c[1] for c in enqueued] == ["draft_reviewer_clarification_job"]

    session.expire_all()
    assert session.get(Inquiry, iid).status == "awaiting_clarification"
    event = session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.to_state == "awaiting_clarification")).scalar_one()
    assert event.actor == REVIEWER                    # the HUMAN edge
    assert event.detail["reviewer_request"] is True
    assert "note" not in event.detail           # free text never inline
    note = session.get(ReviewerNote, uuid.UUID(event.detail["note_id"]))
    assert (note.kind, note.text) == ("clarification",
                                      "Kunde meint vermutlich Edelstahl")
    view = client.get(f"/inquiries/{iid}/review").json()
    assert view["clarifications"][0]["note"] ==         "Kunde meint vermutlich Edelstahl"
    assert view["parked"]["note"] == "Kunde meint vermutlich Edelstahl"
    clarification = session.get(Clarification, uuid.UUID(body["id"]))
    assert clarification.status == "draft" and clarification.draft_email is None
    kinds = {(e.get("field"), e["kind"]) for e in clarification.missing_fields}
    assert kinds == {("werkstoff", "verify"), ("medium", "missing"),
                     (None, "question")}

    seen = {}

    def fake_draft(session_, inquiry, report, matrix, **kw):
        seen["report"] = report
        seen["labels"] = matrix["absperrklappe"]["werkstoff"]["label_de"]
        return DraftResult(
            subject="AW: Anfrage Klappen",
            body=("Sehr geehrte Damen und Herren,\n\nkönnen Sie den "
                  "Werkstoff GGG40 bestätigen und das Medium nennen?\n\n"
                  "Mit freundlichen Grüßen"))

    monkeypatch.setattr(job_mod, "draft_clarification", fake_draft)
    job_mod.draft_reviewer_clarification_job(body["id"])
    # the model saw the FIELD list only — free text never reaches it
    assert seen["report"].verify == [
        {"line_no": 1, "field": "werkstoff", "value": "GGG40"}]
    assert seen["report"].missing == [{"line_no": 1, "field": "medium"}]
    session.expire_all()
    draft = session.get(Clarification, clarification.id).draft_email
    assert "Wird ein Abnahmeprüfzeugnis 3.1 benötigt?" in draft
    assert draft.index("Abnahmeprüfzeugnis") < draft.index(
        "Mit freundlichen Grüßen")

    # the normal approve/send path
    assert client.post(f"/clarifications/{clarification.id}/approve"
                       ).status_code == 200
    send_clarification_job(str(clarification.id))
    session.expire_all()
    assert session.get(Clarification, clarification.id).status == "sent"
    assert session.get(Inquiry, iid).status == "awaiting_clarification"
    (mail,) = FakeSMTP.sent
    assert mail["To"] == session.get(Inquiry, iid).sender_email
    out = session.execute(select(OutboundMessage).where(
        OutboundMessage.clarification_id == clarification.id)).scalar_one()

    # the answer routes home and re-enters extraction (whole-conversation
    # re-extract -> new quote version is the existing merge flow)
    reply = EmailMessage()
    reply["From"] = session.get(Inquiry, iid).sender_email
    reply["Subject"] = "AW: Anfrage Klappen"
    reply["Message-ID"] = f"<{uuid.uuid4()}@kunde.example>"
    reply["In-Reply-To"] = out.message_id_header
    reply.set_content("Edelstahl 1.4408, Medium Trinkwasser, kein 3.1.")
    result = ingest_eml(session, reply.as_bytes())
    session.commit()
    assert result.resumed
    session.expire_all()
    assert session.get(Inquiry, iid).status == "extracting"
    assert session.get(Clarification, clarification.id).status == "answered"

    # ...and the answer actually gets processed. An in_review inquiry
    # always has a quote, and the extraction stage used to refuse any
    # inquiry with one: the job failed 3x into the failed registry and
    # the customer's answer sat unprocessed in 'extracting'.
    position = session.execute(select(Position).where(
        Position.inquiry_id == iid)).scalar_one()
    answered = reread(line_no=1, specs={
        "dn": "DN65", "pn": "PN16", "werkstoff": "1.4408",
        "anschluss": "Zwischenflansch", "medium": "Trinkwasser"})
    after_round(session, iid, answered, monkeypatch)
    assert session.get(Inquiry, iid).status == "in_review"
    assert current_quote_of(session, iid).version == 2
    again = session.execute(select(Position).where(
        Position.inquiry_id == iid)).scalar_one()
    assert again.id == position.id           # old quote lines still point here
    assert again.specs["werkstoff"] == "1.4408"
    assert again.specs["medium"] == "trinkwasser"


def reread(line_no=1, specs=None, quantity="5 Stk",
           family="absperrklappe", confidence=0.97):
    """The mocked whole-conversation re-read of one round. confidence:
    one value for every field, or {field: value} over a 0.97 default."""
    from app.extraction import ExtractedPositionV4, ExtractionResultV4
    specs = specs or {}
    per_field = (confidence if isinstance(confidence, dict)
                 else {k: confidence for k in specs})
    return ExtractionResultV4(positions=[ExtractedPositionV4(
        line_no=line_no, quantity=quantity, product_family=family,
        source_text="5 Klappen DN65 PN16",
        specs=specs, confidence={k: per_field.get(k, 0.97)
                                 for k in specs})])


def after_round(session, iid, result, monkeypatch):
    """extracting -> gap_check -> matching -> pricing, as the queue
    would run them (extraction mocked, everything else real)."""
    import app.workers.extraction as extraction_worker
    from app.workers.gap_check import run_gap_check
    monkeypatch.setattr(extraction_worker, "extract",
                        lambda *a, **k: result)
    extraction_worker.extract_inquiry(str(iid))
    run_gap_check(str(iid))
    session.expire_all()
    if session.get(Inquiry, iid).status == "matching":
        run_matching(str(iid))
        run_pricing(str(iid))
    session.expire_all()


def current_quote_of(session, iid):
    return session.execute(select(Quote).where(Quote.inquiry_id == iid)
                           .order_by(Quote.version.desc())).scalars().first()


def reviewer_round(client, session, iid, fields=None):
    """in_review -> awaiting_clarification -> reply routed home ->
    extracting, with the drafting/sending machinery short-circuited."""
    r = client.post(f"/inquiries/{iid}/request-clarification", json={
        "fields": fields or [], "questions": ["Bitte bestätigen."]})
    assert r.status_code == 200, r.text
    session.expire_all()
    inquiry = session.get(Inquiry, iid)
    transition(session, inquiry, S.EXTRACTING, actor="worker:intake")
    session.commit()


@db
def test_reviewer_round_keeps_what_the_reviewer_decided(
        client, session, monkeypatch):
    """The re-read after a reviewer round updates positions in place.
    A spec the reviewer corrected stays while the conversation still
    reads the corrected value; a product the reviewer chose stays while
    the position's matcher input is unchanged; a manual price carries
    while the same product is offered."""
    from app.models import MatchCandidate
    from app.review import choose_match, edit_spec, override_line
    iid = reviewed_inquiry(session, specs={
        "dn": 65, "pn": 16, "werkstoff": "GGG40", "anschluss": "wafer",
        "medium": "wasser"})
    position = session.execute(select(Position).where(
        Position.inquiry_id == iid)).scalar_one()
    candidates = session.execute(select(MatchCandidate).where(
        MatchCandidate.position_id == position.id)
        .order_by(MatchCandidate.rank)).scalars().all()
    assert candidates
    choose_match(session, position.id, candidates[-1].id, REVIEWER)
    session.commit()
    line = next(ln for ln in current_quote_of(session, iid).lines
                if ln.position_id == position.id)
    override_line(session, line.id, "unit_price", "99.50", REVIEWER)
    session.commit()

    reviewer_round(client, session, iid)
    # the customer's answer changes nothing about this position
    after_round(session, iid, reread(specs={
        "dn": "DN65", "pn": "PN16", "werkstoff": "GGG40",
        "anschluss": "Zwischenflansch", "medium": "Wasser"}), monkeypatch)
    assert session.get(Inquiry, iid).status == "in_review"
    quote = current_quote_of(session, iid)
    (line,) = [ln for ln in quote.lines if ln.position_id == position.id]
    assert line.product_id == candidates[-1].product_id   # choice kept
    assert str(line.unit_price) == "99.50"                # price kept
    kept = session.execute(select(MatchCandidate).where(
        MatchCandidate.position_id == position.id,
        MatchCandidate.chosen)).scalar_one()
    assert kept.product_id == candidates[-1].product_id

    # a reviewer spec correction survives a re-read that still says the
    # original value — and an answer stating something new is flagged
    session.expire_all()
    edit_spec(session, position.id, "werkstoff", "1.4408", REVIEWER)
    session.commit()
    reviewer_round(client, session, iid)
    after_round(session, iid, reread(specs={
        "dn": "DN65", "pn": "PN16", "werkstoff": "GGG40",
        "anschluss": "Zwischenflansch", "medium": "Wasser"}), monkeypatch)
    session.expire_all()
    position = session.get(Position, position.id)
    assert position.specs["werkstoff"] == "1.4408"
    assert "werkstoff" not in (position.uncertain or {})


@db
def test_reviewer_round_flags_what_it_cannot_merge(client, session,
                                                  monkeypatch):
    """A customer answer that contradicts a reviewer's correction is taken
    but flagged uncertain; a line the re-read no longer contains is never
    deleted (old quote lines point at it) and is named for the reviewer."""
    from app.review import edit_spec, review_bundle
    iid = reviewed_inquiry(session)
    position = session.execute(select(Position).where(
        Position.inquiry_id == iid)).scalar_one()
    edit_spec(session, position.id, "werkstoff", "1.4408", REVIEWER)
    session.commit()
    reviewer_round(client, session, iid)
    after_round(session, iid, reread(line_no=2, specs={
        "dn": "DN80", "pn": "PN16", "werkstoff": "GGG40",
        "anschluss": "Zwischenflansch"}), monkeypatch)
    assert session.get(Inquiry, iid).status == "in_review"
    rows = session.execute(select(Position).where(
        Position.inquiry_id == iid).order_by(Position.line_no)
    ).scalars().all()
    assert [p.line_no for p in rows] == [1, 2]
    event = session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.actor == "worker:extraction")
        .order_by(InquiryEvent.created_at.desc())).scalars().first()
    assert event.detail["vanished_positions"] == [1]
    assert event.detail["added_positions"] == [2]
    bundle = review_bundle(session, iid)
    notes = " ".join(bundle["revision_notes"])
    assert "Position 1" in notes and "nicht mehr" in notes

    # line 1 comes back with a werkstoff that contradicts the reviewer
    reviewer_round(client, session, iid)
    after_round(session, iid, reread(line_no=1, specs={
        "dn": "DN65", "pn": "PN16", "werkstoff": "1.4301",
        "anschluss": "Zwischenflansch"}), monkeypatch)
    session.expire_all()
    position = session.get(Position, position.id)
    assert position.specs["werkstoff"] == "1.4301"
    assert "werkstoff" in position.uncertain
    notes = " ".join(review_bundle(session, iid)["revision_notes"])
    assert "Werkstoff" in notes or "werkstoff" in notes


AS_READ = {"dn": "DN65", "pn": "PN16", "werkstoff": "GGG40",
           "anschluss": "Zwischenflansch"}


def _latest_extraction(session, iid):
    return session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.actor == "worker:extraction")
        .order_by(InquiryEvent.created_at.desc())).scalars().first()


@db
def test_a_confidence_wobble_never_drops_the_reviewers_product_choice(
        client, session, monkeypatch):
    """Positions with an uncertain field are exactly the ones where the
    reviewer has to pick the product. The re-read compared the uncertain
    map WITH its numbers: dn read at 0.60, then 0.55 (a reasoning model
    at temperature 1) dropped the candidates, nothing was chosen, and
    the next quote silently offered rank 1 instead of the reviewer's
    product. The matcher reads only which fields are uncertain."""
    from decimal import Decimal

    from app.models import CatalogImportBatch, CatalogProduct, MatchCandidate
    from app.review import choose_match, review_bundle
    twins = CatalogImportBatch(
        source_filename=f"twins-{uuid.uuid4().hex[:8]}.001", active=True)
    session.add(twins)
    session.flush()
    for suffix in ("A", "B"):
        session.add(CatalogProduct(
            import_batch_id=twins.id,
            article_no=f"AK-65-16-TWIN-{suffix}-{uuid.uuid4().hex[:4]}",
            name=f"Absperrklappe DN65 PN16 Sphäroguss {suffix}",
            product_family="absperrklappe",
            attributes={"dn": 65, "pn": 16, "werkstoff": "GGG40",
                        "anschluss": "wafer", "t_max_c": 120},
            list_price=Decimal("100.00")))
    session.commit()
    twins_id = twins.id
    try:
        iid = reviewed_inquiry(session, uncertain={"dn": 0.6},
                               confidence={"dn": 0.6, "pn": 0.97,
                                           "werkstoff": 0.97,
                                           "anschluss": 0.97})
        position = session.execute(select(Position).where(
            Position.inquiry_id == iid)).scalar_one()
        first, second = session.execute(select(MatchCandidate).where(
            MatchCandidate.position_id == position.id)
            .order_by(MatchCandidate.rank)).scalars().all()
        assert not first.chosen and not second.chosen   # open: dn unsicher
        choose_match(session, position.id, second.id, REVIEWER)
        session.commit()

        reviewer_round(client, session, iid)
        after_round(session, iid, reread(specs=AS_READ,
                                         confidence={"dn": 0.55}),
                    monkeypatch)
        assert session.get(Inquiry, iid).status == "in_review"
        assert _latest_extraction(session, iid).detail[
            "rematched_positions"] == []
        (line,) = current_quote_of(session, iid).lines
        assert line.product_id == second.product_id
        position = session.get(Position, position.id)
        assert position.uncertain == {"dn": 0.55}
        assert review_bundle(session, iid)["revision_notes"] == []
    finally:
        session.rollback()
        session.execute(text("UPDATE catalog_import_batch SET active=false "
                             "WHERE id=:b"), {"b": str(twins_id)})
        session.commit()


def _answered_round(client, session, iid, field, reply):
    """A reviewer round asking about `field`, sent, and answered by the
    customer's mail (the real intake path closes it as answered)."""
    r = client.post(f"/inquiries/{iid}/request-clarification",
                    json={"fields": [{"line_no": 1, "field": field}]})
    assert r.status_code == 200, r.text
    clarification = session.get(Clarification, uuid.UUID(r.json()["id"]))
    clarification.status = "sent"
    clarification.sent_at = datetime.now(timezone.utc)
    session.commit()
    assert _customer_reply(session, iid, reply).resumed
    session.expire_all()
    assert session.get(Clarification, clarification.id).status == "answered"


@db
@pytest.mark.parametrize("asked,taken", [("dn", True), ("medium", False)])
def test_an_answer_to_the_reviewers_question_is_never_dropped(
        client, session, monkeypatch, asked, taken):
    """The reviewer corrected DN65 to DN80 and asked the customer about
    the DN; the customer answered 'Nein, DN65 ist richtig'. The re-read
    equalled the correction's old value, which read as 'the conversation
    still says what you corrected': the reviewer's 80 was kept with
    confidence 1.0, auto-matched, and the note said the correction
    stands. An answer to the question asked is taken and flagged; a
    round about something else keeps the reviewer's value."""
    from app.models import MatchCandidate
    from app.review import edit_spec, review_bundle
    iid = reviewed_inquiry(session)
    position = session.execute(select(Position).where(
        Position.inquiry_id == iid)).scalar_one()
    edit_spec(session, position.id, "dn", "DN80", REVIEWER)
    session.commit()
    _answered_round(client, session, iid, asked,
                    "Nein, DN65 ist richtig.")
    after_round(session, iid, reread(specs=AS_READ), monkeypatch)
    assert session.get(Inquiry, iid).status == "in_review"
    position = session.get(Position, position.id)
    detail = _latest_extraction(session, iid).detail
    notes = " ".join(review_bundle(session, iid)["revision_notes"])
    if taken:
        assert position.specs["dn"] == 65
        assert "dn" in position.uncertain
        assert detail["replaced_reviewer_values"] == [
            {"line_no": 1, "field": "dn", "reviewer": "80",
             "reading": "65"}]
        assert "Kundenantwort (65) weicht von Ihrer Korrektur (80) ab" \
            in notes
        assert not session.execute(select(MatchCandidate).where(
            MatchCandidate.position_id == position.id,
            MatchCandidate.chosen)).scalars().all()
    else:
        assert position.specs["dn"] == 80
        assert "dn" not in (position.uncertain or {})
        assert detail["kept_reviewer_values"] == [{"line_no": 1,
                                                   "field": "dn"}]


@db
def test_a_twice_corrected_field_keeps_the_reviewers_final_value(
        client, session, monkeypatch):
    """65 -> 80 -> 100: only the latest (old, new) pair ('80', '100') was
    kept, so a re-read still saying the original 65 read as a customer
    answer — the reviewer's final 100 was replaced by the value they had
    rejected twice, and the note said the customer stated it. A value the
    reviewer set replaces no reading; one a re-read brought in does."""
    from app.review import edit_spec, review_bundle
    iid = reviewed_inquiry(session)
    position = session.execute(select(Position).where(
        Position.inquiry_id == iid)).scalar_one()
    edit_spec(session, position.id, "dn", "DN80", REVIEWER)
    edit_spec(session, position.id, "dn", "DN100", REVIEWER)
    session.commit()
    reviewer_round(client, session, iid)
    after_round(session, iid, reread(specs=AS_READ), monkeypatch)
    position = session.get(Position, position.id)
    assert position.specs["dn"] == 100
    assert "dn" not in (position.uncertain or {})
    notes = " ".join(review_bundle(session, iid)["revision_notes"])
    assert "Ihre Korrektur bleibt bestehen" in notes
    assert "Kundenantwort" not in notes

    # the customer answers DN125 (taken, flagged); the reviewer overrules
    # it with DN150 — a later re-read still carrying the customer's 125
    # is what the reviewer decided against, not a new answer
    _answered_round(client, session, iid, "dn", "DN125 bitte.")
    after_round(session, iid, reread(specs={**AS_READ, "dn": "DN125"}),
                monkeypatch)
    position = session.get(Position, position.id)
    assert position.specs["dn"] == 125 and "dn" in position.uncertain
    edit_spec(session, position.id, "dn", "DN150", REVIEWER)
    session.commit()
    reviewer_round(client, session, iid)
    after_round(session, iid, reread(specs={**AS_READ, "dn": "DN125"}),
                monkeypatch)
    position = session.get(Position, position.id)
    assert position.specs["dn"] == 150
    assert "dn" not in (position.uncertain or {})


@db
def test_revision_refuses_readings_that_repeat_a_line_number(
        client, session, monkeypatch):
    """Updating positions BY line_no let a second reading with the same
    number overwrite the first: the customer's DN100 x5 line vanished,
    the quote shrank, and no revision note named it. The schema rejects
    such output as a failed call; a result that bypassed it (built
    without validation here) fails the job too, positions untouched."""
    import app.workers.extraction as extraction_worker
    from app.extraction import ExtractedPositionV4, ExtractionResultV4
    iid = reviewed_inquiry(session)
    reviewer_round(client, session, iid)

    def reading(dn, quantity):
        return ExtractedPositionV4(
            line_no=1, quantity=quantity, product_family="absperrklappe",
            source_text=f"{quantity} Klappen {dn}",
            specs={"dn": dn, "pn": "PN16"},
            confidence={"dn": 0.97, "pn": 0.97})

    with pytest.raises(Exception, match="duplicate line_no"):
        ExtractionResultV4(positions=[reading("DN100", "5 Stk"),
                                      reading("DN150", "8 Stk")])
    unchecked = ExtractionResultV4.model_construct(
        references_previous=False, lieferadresse=None,
        positions=[reading("DN100", "5 Stk"), reading("DN150", "8 Stk")])
    monkeypatch.setattr(extraction_worker, "extract",
                        lambda *a, **k: unchecked)
    with pytest.raises(ValueError, match="repeat a line_no"):
        extraction_worker.extract_inquiry(str(iid))
    session.expire_all()
    assert session.get(Inquiry, iid).status == "extracting"
    rows = session.execute(select(Position).where(
        Position.inquiry_id == iid)).scalars().all()
    assert [(p.line_no, p.specs["dn"], str(p.quantity)) for p in rows] \
        == [(1, 65, "5.000")]


@db
def test_reviewer_round_rematches_on_the_pinned_batch(client, session,
                                                    monkeypatch):
    """The pass after a reviewer round re-matches changed positions on the
    batch the inquiry was pinned to — a catalog activated meanwhile must
    not mix two generations into one quote (hard rule)."""
    from decimal import Decimal

    from app.models import CatalogImportBatch, CatalogProduct, MatchCandidate
    iid = reviewed_inquiry(session)
    position = session.execute(select(Position).where(
        Position.inquiry_id == iid)).scalar_one()
    decoy = CatalogImportBatch(
        source_filename=f"decoy-{uuid.uuid4().hex[:8]}.001", active=True)
    session.add(decoy)
    session.flush()
    session.add(CatalogProduct(
        import_batch_id=decoy.id, article_no=f"DECOY-{uuid.uuid4().hex[:6]}",
        name="Absperrklappe DN100 PN16 Sphäroguss",
        product_family="absperrklappe",
        attributes={"dn": 100, "pn": 16, "werkstoff": "GGG40",
                    "anschluss": "wafer"},
        list_price=Decimal("1.00")))
    session.commit()
    decoy_id = decoy.id
    try:
        reviewer_round(client, session, iid)
        # the answer changes the DN: this position is matched again
        after_round(session, iid, reread(specs={
            "dn": "DN100", "pn": "PN16", "werkstoff": "GGG40",
            "anschluss": "Zwischenflansch"}), monkeypatch)
        assert session.get(Inquiry, iid).status == "in_review"
        candidates = session.execute(select(MatchCandidate).where(
            MatchCandidate.position_id == position.id)).scalars().all()
        batches = {session.get(CatalogProduct, c.product_id).import_batch_id
                   for c in candidates}
        assert decoy_id not in batches, "re-match drifted to the new batch"
    finally:
        # never leave the decoy ACTIVE (it would become every later
        # test's catalog); delete it when nothing references it
        session.rollback()
        session.execute(text("UPDATE catalog_import_batch SET active=false "
                             "WHERE id=:b"), {"b": str(decoy_id)})
        session.commit()
        try:
            session.execute(text("DELETE FROM catalog_product "
                                 "WHERE import_batch_id=:b"),
                            {"b": str(decoy_id)})
            session.execute(text("DELETE FROM catalog_import_batch "
                                 "WHERE id=:b"), {"b": str(decoy_id)})
            session.commit()
        except sqlalchemy.exc.IntegrityError:
            session.rollback()


@db
def test_only_a_human_can_send_an_inquiry_back_to_the_customer(
        client, session):
    iid = reviewed_inquiry(session)
    assert TestClient(app).post(
        f"/inquiries/{iid}/request-clarification",
        json={"questions": ["x?"]}).status_code == 401
    with pytest.raises(ReviewError) as refused:
        request_clarification(session, iid, "worker:gap_check",
                              questions=["x?"])
    assert refused.value.status == 403
    session.rollback()
    inquiry = session.get(Inquiry, iid)
    with pytest.raises(HumanRequired):
        transition(session, inquiry, S.AWAITING_CLARIFICATION,
                   actor="Worker:review")
    session.rollback()
    session.expire_all()
    assert session.get(Inquiry, iid).status == "in_review"


@db
def test_request_validation(client, session):
    iid = reviewed_inquiry(session)
    url = f"/inquiries/{iid}/request-clarification"
    for payload in ({}, {"fields": [], "questions": ["  "]},
                    {"fields": [{"line_no": 1, "field": "farbe"}]},
                    {"fields": [{"line_no": 7, "field": "dn"}]},
                    {"fields": ["dn"]},
                    {"questions": ["?"] * 11},
                    {"questions": ["x" * 501]}):
        response = client.post(url, json=payload)
        assert response.status_code == 422, payload
    session.expire_all()
    assert session.get(Inquiry, iid).status == "in_review"
    assert not session.execute(select(Clarification).where(
        Clarification.inquiry_id == iid)).scalars().all()

    sent = sent_inquiry(client, session)
    assert client.post(f"/inquiries/{sent}/request-clarification",
                       json={"questions": ["x?"]}).status_code == 409


@db
def test_reviewer_rounds_count_against_the_cap(client, session,
                                               monkeypatch):
    iid = reviewed_inquiry(session)
    for round_no in (1, 2):
        session.add(Clarification(inquiry_id=iid, round_no=round_no,
                                  missing_fields=[], status="answered"))
    session.commit()
    r = client.post(f"/inquiries/{iid}/request-clarification",
                    json={"questions": ["Liefertermin fix?"]})
    assert r.status_code == 409 and "Rückfragen-Limit" in r.json()["detail"]
    session.expire_all()
    assert session.get(Inquiry, iid).status == "in_review"

    monkeypatch.setattr(settings, "clarification_max_rounds", 3)
    r = client.post(f"/inquiries/{iid}/request-clarification",
                    json={"questions": ["Liefertermin fix?"]})
    assert r.status_code == 200 and r.json()["round"] == 3


@db
def test_question_only_round_needs_no_model(client, session, enqueued):
    iid = reviewed_inquiry(session)
    enqueued.clear()
    r = client.post(f"/inquiries/{iid}/request-clarification",
                    json={"questions": ["Ist Lieferung in KW 40 möglich?"]})
    assert r.status_code == 200 and r.json()["drafting"] is False
    assert enqueued == []
    session.expire_all()
    draft = session.get(Clarification, uuid.UUID(r.json()["id"])).draft_email
    assert "- Ist Lieferung in KW 40 möglich?" in draft
    assert draft.rstrip().endswith("Mit freundlichen Grüßen")


@db
def test_draft_job_never_overwrites_a_human_text(client, session,
                                                 monkeypatch):
    import app.workers.review_drafting as job_mod
    iid = reviewed_inquiry(session)
    r = client.post(f"/inquiries/{iid}/request-clarification",
                    json={"fields": [{"line_no": 1, "field": "medium"}]})
    cid = r.json()["id"]
    assert client.patch(f"/clarifications/{cid}",
                        json={"draft": "Mein eigener Text."}
                        ).status_code == 200
    monkeypatch.setattr(job_mod, "draft_clarification",
                        lambda *a, **k: DraftResult(subject="s", body="LLM"))
    job_mod.draft_reviewer_clarification_job(cid)
    session.expire_all()
    assert session.get(Clarification, uuid.UUID(cid)).draft_email == \
        "Mein eigener Text."


@db
def test_schema_invalid_reviewer_round_draft_is_a_visible_failed_call(
        client, session, monkeypatch):
    """chat() flushes its row into the job's session; the gate failed
    after it and the job's rollback took the row — no registry entry for
    a paid call, and every retry paid again unseen."""
    import app.llm as llm_mod
    import app.workers.review_drafting as job_mod
    from app.drafting import DraftInvalid
    from app.models import LlmCall
    for name, value in (("llm_endpoint", "http://llm.invalid"),
                        ("llm_api_key", "k"), ("llm_model", "kimi-k3"),
                        ("llm_provider", ""), ("llm_record_to", "")):
        monkeypatch.setattr(settings, name, value)

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "kein JSON"}}],
                    "usage": {}}

    monkeypatch.setattr(llm_mod.httpx, "post", lambda *a, **k: Response())
    iid = reviewed_inquiry(session)
    r = client.post(f"/inquiries/{iid}/request-clarification",
                    json={"fields": [{"line_no": 1, "field": "medium"}]})
    cid = r.json()["id"]
    with pytest.raises(DraftInvalid):
        job_mod.draft_reviewer_clarification_job(cid)
    session.expire_all()
    (row,) = session.execute(select(LlmCall).where(
        LlmCall.inquiry_id == iid, LlmCall.task == "draft")).scalars()
    assert row.success is False
    assert row.error.startswith("invalid output")
    assert session.get(Clarification, uuid.UUID(cid)).draft_email is None


@db
def test_empty_or_stale_drafts_are_never_sent(client, session):
    from app.workers.drafting import send_clarification_job
    iid = reviewed_inquiry(session)
    r = client.post(f"/inquiries/{iid}/request-clarification",
                    json={"fields": [{"line_no": 1, "field": "medium"}]})
    cid = r.json()["id"]
    # still being drafted: approving would mail an empty body
    assert client.post(f"/clarifications/{cid}/approve").status_code == 409

    client.patch(f"/clarifications/{cid}", json={"draft": "Medium?"})
    # a customer mail re-entered extraction meanwhile
    inquiry = session.get(Inquiry, iid)
    transition(session, inquiry, S.EXTRACTING, actor="worker:intake")
    session.commit()
    r = client.post(f"/clarifications/{cid}/approve")
    assert r.status_code == 409 and "veraltet" in r.json()["detail"]
    bundle = client.get(f"/inquiries/{iid}/review").json()
    assert bundle["clarifications"][0]["stale"] is True

    # a row approved before the move is refused by the worker, pre-SMTP,
    # and closed for good: stale never turns fresh again
    session.get(Clarification, uuid.UUID(cid)).status = "approved"
    session.commit()
    send_clarification_job(cid)
    assert FakeSMTP.sent == []
    session.expire_all()
    assert session.get(Clarification, uuid.UUID(cid)).status == "superseded"


@db
def test_draft_job_skips_a_round_the_inquiry_moved_past(client, session,
                                                        monkeypatch):
    """A customer mail re-entered extraction before the worker ran: the
    positions asked about may be gone — no model call, no draft."""
    import app.workers.review_drafting as job_mod
    iid = reviewed_inquiry(session)
    cid = client.post(f"/inquiries/{iid}/request-clarification", json={
        "fields": [{"line_no": 1, "field": "medium"}]}).json()["id"]
    transition(session, session.get(Inquiry, iid), S.EXTRACTING,
               actor="worker:intake")
    session.commit()

    def must_not_run(*a, **k):
        raise AssertionError("model called for a stale round")

    monkeypatch.setattr(job_mod, "draft_clarification", must_not_run)
    assert "stale" in job_mod.draft_reviewer_clarification_job(cid)
    session.expire_all()
    assert session.get(Clarification, uuid.UUID(cid)).draft_email is None


def _customer_reply(session, iid, text_):
    """The customer answers on their own thread (the weak reply path)."""
    first = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == iid)
        .order_by(InboundMessage.received_at)).scalars().first()
    reply = EmailMessage()
    reply["From"] = session.get(Inquiry, iid).sender_email
    reply["Subject"] = "AW: Anfrage Klappen"
    reply["Message-ID"] = f"<{uuid.uuid4()}@kunde.example>"
    reply["In-Reply-To"] = first.message_id_header
    reply.set_content(text_)
    result = ingest_eml(session, reply.as_bytes())
    session.commit()
    return result


def _rounds(client, iid):
    bundle = client.get(f"/inquiries/{iid}/review").json()
    return {c["round"]: (c["status"], c["stale"])
            for c in bundle["clarifications"]}


@db
def test_abandoned_round_never_comes_back_when_the_inquiry_waits_again(
        client, session, monkeypatch):
    """A reviewer round the customer overtook (reply before approval) was
    judged stale only by the inquiry's status: once the re-read waited
    again (here: a new engine round in gap_check) the old draft was
    approvable and went out next to the new one - two question mails.
    It is now superseded at the resume and never counts, never sends."""
    import app.workers.gap_check as gap_worker
    from app.workers.drafting import send_clarification_job
    iid = reviewed_inquiry(session)
    r = client.post(f"/inquiries/{iid}/request-clarification",
                    json={"questions": ["ALTE FRAGE Runde 1?"]})
    assert r.status_code == 200
    old = r.json()["id"]

    assert _customer_reply(session, iid, "Medium ist Wasser.").resumed
    session.expire_all()
    assert session.get(Clarification, uuid.UUID(old)).status == "superseded"
    assert _rounds(client, iid) == {1: ("superseded", True)}

    monkeypatch.setattr(gap_worker, "draft_clarification",
                        lambda *a, **k: DraftResult(
                            subject="s", body="NEUE FRAGE Werkstoff?"))
    after_round(session, iid, reread(specs={
        "dn": "DN65", "pn": "PN16", "anschluss": "Zwischenflansch"}),
        monkeypatch)
    assert session.get(Inquiry, iid).status == "gap_check"
    new = session.execute(select(Clarification).where(
        Clarification.inquiry_id == iid, Clarification.round_no == 2)
    ).scalar_one()
    assert new.status == "draft"
    assert _rounds(client, iid) == {1: ("superseded", True),
                                    2: ("draft", False)}

    assert client.post(f"/clarifications/{old}/approve").status_code == 409
    send_clarification_job(old)
    assert client.post(f"/clarifications/{new.id}/approve"
                       ).status_code == 200
    send_clarification_job(str(new.id))
    (mail,) = FakeSMTP.sent                       # ONE question mail
    assert "NEUE FRAGE" in mail.get_content()
    assert "ALTE FRAGE" not in mail.get_content()
    session.expire_all()
    assert session.get(Inquiry, iid).status == "awaiting_clarification"
    assert session.get(Clarification, uuid.UUID(old)).status == "superseded"


@db
def test_only_the_round_the_inquiry_waits_on_is_sendable(client, session):
    """The send-time predicate judges the ROUND, not the status: a round
    left unsent by an older path (no supersession recorded) is refused
    once the inquiry waits on something else - a newer reviewer round -
    by the send job (an approved row from before, e.g. a connect failure
    awaiting its retry) and the review page alike."""
    from app.workers.drafting import send_clarification_job
    iid = reviewed_inquiry(session)
    first = client.post(f"/inquiries/{iid}/request-clarification",
                        json={"questions": ["ALTE FRAGE?"]}).json()["id"]
    # the inquiry left the wait WITHOUT superseding (legacy row) and came
    # back to in_review
    inquiry = session.get(Inquiry, iid)
    for to in (S.EXTRACTING, S.GAP_CHECK, S.MATCHING, S.PRICING,
               S.IN_REVIEW):
        transition(session, inquiry, to, actor="worker:test")
    session.commit()
    assert _rounds(client, iid)[1] == ("draft", True)

    # an 'approved' legacy row: while the inquiry waits on a NEWER round
    # it is stale by round alone (the status would pass)
    session.get(Clarification, uuid.UUID(first)).status = "approved"
    session.commit()
    second = client.post(f"/inquiries/{iid}/request-clarification",
                         json={"questions": ["NEUE FRAGE?"]})
    assert second.status_code == 200 and second.json()["round"] == 2
    session.expire_all()
    assert session.get(Clarification, uuid.UUID(first)).status == \
        "superseded"                        # the new request closed it
    session.get(Clarification, uuid.UUID(first)).status = "approved"
    session.commit()                        # (re-opened: predicate alone)
    assert _rounds(client, iid) == {1: ("approved", True),
                                    2: ("draft", False)}
    assert "nothing sent" in send_clarification_job(first)
    assert FakeSMTP.sent == []
    session.expire_all()
    assert session.get(Clarification, uuid.UUID(first)).status == \
        "superseded"

    # the round the inquiry waits on still goes out
    assert client.post(f"/clarifications/{second.json()['id']}/approve"
                       ).status_code == 200
    send_clarification_job(second.json()["id"])
    (mail,) = FakeSMTP.sent
    assert "NEUE FRAGE?" in mail.get_content()


@db
def test_a_park_is_not_the_wait_of_an_older_draft(client, session):
    """awaiting_clarification entered by a gap-check park (no positions,
    rounds exhausted, phone) belongs to no round: a draft left over from
    an earlier wait stays stale even though it is the newest round."""
    iid = reviewed_inquiry(session)
    cid = client.post(f"/inquiries/{iid}/request-clarification",
                      json={"questions": ["ALTE FRAGE?"]}).json()["id"]
    inquiry = session.get(Inquiry, iid)
    transition(session, inquiry, S.EXTRACTING, actor="worker:test")
    transition(session, inquiry, S.GAP_CHECK, actor="worker:extraction")
    transition(session, inquiry, S.AWAITING_CLARIFICATION,
               actor="worker:gap_check", detail={"no_positions": True})
    session.commit()
    assert _rounds(client, iid) == {1: ("draft", True)}
    r = client.post(f"/clarifications/{cid}/approve")
    assert r.status_code == 409 and "veraltet" in r.json()["detail"]
    session.expire_all()
    assert session.get(Clarification, uuid.UUID(cid)).status == "superseded"
    assert FakeSMTP.sent == []


@db
def test_superseded_rounds_do_not_use_up_the_cap(client, session):
    iid = reviewed_inquiry(session)
    session.add(Clarification(inquiry_id=iid, round_no=1, missing_fields=[],
                              status="superseded"))
    session.add(Clarification(inquiry_id=iid, round_no=2, missing_fields=[],
                              status="answered"))
    session.commit()
    r = client.post(f"/inquiries/{iid}/request-clarification",
                    json={"questions": ["Liefertermin fix?"]})
    assert r.status_code == 200, r.text
    assert r.json()["round"] == 3                 # numbering stays unique


def test_free_text_questions_go_in_verbatim_before_the_closing():
    body = "Sehr geehrte Damen und Herren,\n\nFrage?\n\nMit freundlichen Grüßen"
    out = append_questions(body, ["Zeugnis 3.1?", "Farbe RAL 5015?"])
    assert out.endswith("Mit freundlichen Grüßen")
    assert "- Zeugnis 3.1?\n- Farbe RAL 5015?" in out
    assert out.index("Zeugnis") < out.index("Mit freundlichen")
    # no closing: appended at the end, nothing lost
    assert append_questions("Text", ["A?"]).endswith("- A?")
    assert append_questions("Text", []) == "Text"


SECRET = "Herr Huber, Tel. 0664 1234567, huber@gmx.at"


def _served(client, iid) -> str:
    """Everything the API serves about one inquiry, as one string."""
    import json
    return json.dumps([client.get(f"/inquiries/{iid}/{route}").json()
                       for route in ("review", "events", "clarifications")],
                      ensure_ascii=False)


@db
def test_reviewer_free_text_is_gone_after_the_art17_purge(client, session):
    """Review finds: reviewer notes and reject reasons sat in the
    append-only inquiry_event.detail, and a round's free-text questions
    in clarification.missing_fields — all survived purge_inquiry (the
    draft BUILT from the questions was blanked, the questions were
    not), and the API kept serving them. After a purge no reviewer free
    text is left anywhere the API serves."""
    from app.redaction import purge_inquiry
    asked = reviewed_inquiry(session)
    r = client.post(f"/inquiries/{asked}/request-clarification", json={
        "questions": [f"Lieferung an Baustelle z. Hd. {SECRET}?"],
        "note": f"Rückruf {SECRET}"})
    assert r.status_code == 200, r.text
    assert "0664 1234567" in _served(client, asked)   # the reviewer sees it
    lost = sent_inquiry(client, session)
    assert client.post(f"/inquiries/{lost}/outcome", json={
        "outcome": "lost", "loss_reason": "preis",
        "note": SECRET}).status_code == 200
    rejected = reviewed_inquiry(session)
    assert client.post(f"/inquiries/{rejected}/reject",
                       json={"reason": SECRET}).status_code == 200

    for iid in (asked, lost, rejected):
        session.expire_all()
        # no free text in the append-only trail, ever
        for event in session.execute(select(InquiryEvent).where(
                InquiryEvent.inquiry_id == iid)).scalars():
            assert "0664" not in str(event.detail)
        def notes(_iid=iid):
            session.expire_all()
            return session.execute(select(ReviewerNote).where(
                ReviewerNote.inquiry_id == _iid)).scalars().all()
        assert [SECRET in n.text for n in notes()] == [True]  # kept...
        purge_inquiry(session, iid)
        session.commit()
        assert "0664" not in _served(client, iid)         # ...until purged
        assert all(n.text is None and n.redacted_at for n in notes())
    clarification = session.execute(select(Clarification).where(
        Clarification.inquiry_id == asked)).scalar_one()
    (question,) = [e for e in clarification.missing_fields
                   if e["kind"] == "question"]
    assert question == {"kind": "question", "text": None,
                        "origin": "reviewer"}       # kind survives


# ================================================================ R3

def test_followup_graph_properties():
    """The follow-up sibling of the human-gate graph test."""
    customer, internal = EDGES["customer"], EDGES["internal"]
    for graph in (customer, internal):
        assert set(graph) <= set(FOLLOWUP_STATUSES)
        assert all(targets <= set(FOLLOWUP_STATUSES)
                   for targets in graph.values())
    # customer mail reaches 'sending'/'sent' only through the approval
    assert [s for s, t in customer.items() if "sending" in t] == ["approved"]
    assert [s for s, t in customer.items() if "sent" in t] == ["sending"]
    assert [s for s, t in customer.items() if "approved" in t] == \
        ["drafted", "sending"]
    # internal items can never enter the customer approval path
    reachable = set()
    frontier = {"scheduled"}
    while frontier:
        state = frontier.pop()
        reachable.add(state)
        frontier |= internal[state] - reachable
    assert not reachable & {"drafted", "approved", "sent"}
    assert not set(customer) & {"due", "done"}
    for graph in (customer, internal):
        for terminal in ("cancelled",):
            assert graph[terminal] == set()


def test_cadence_plan_pairs_by_position(monkeypatch):
    monkeypatch.setattr(settings, "followup_cadence_days", "3,5,12,20")
    monkeypatch.setattr(settings, "followup_cadence_kinds",
                        "reminder,customer,customer,escalation")
    assert cadence_plan() == [(3, "reminder"), (5, "customer"),
                              (12, "customer"), (20, "escalation")]
    # one bad day must not shift the later kinds (an internal day turning
    # into a customer mail)
    monkeypatch.setattr(settings, "followup_cadence_days", "3,x,12,20")
    assert cadence_plan() == [(3, "reminder"), (12, "customer"),
                              (20, "escalation")]
    monkeypatch.setattr(settings, "followup_cadence_kinds",
                        "reminder,kunde,customer,escalation")
    assert cadence_plan() == [(3, "reminder"), (12, "customer"),
                              (20, "escalation")]


@db
def test_d3_reminder_mails_the_approving_reviewer_once(client, session):
    iid = sent_inquiry(client, session)
    reminder = touch(session, iid, "reminder")
    before_out = session.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == iid)).scalars().all()
    FakeSMTP.sent = []

    draft_followup_job(str(reminder.id))
    session.expire_all()
    reminder = session.get(FollowUp, reminder.id)
    assert reminder.status == "due" and reminder.sent_at is not None
    assert reminder.recipient == REVIEWER
    (mail,) = FakeSMTP.sent
    assert mail["To"] == REVIEWER
    assert mail["Auto-Submitted"] == "auto-generated"
    assert mail["In-Reply-To"] is None             # not on the customer thread
    assert "nicht an den Kunden" in mail.get_content()
    # no outbound_message row: a staff reply must never route as a customer's
    assert len(session.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == iid)).scalars().all()) == len(before_out)

    draft_followup_job(str(reminder.id))           # a retry sends nothing
    assert len(FakeSMTP.sent) == 1


@db
def test_internal_items_without_smtp_stay_in_app(client, session,
                                                 monkeypatch):
    iid = sent_inquiry(client, session)
    monkeypatch.setattr(settings, "smtp_host", "")
    FakeSMTP.sent = []
    reminder = touch(session, iid, "reminder")
    draft_followup_job(str(reminder.id))
    session.expire_all()
    reminder = session.get(FollowUp, reminder.id)
    assert reminder.status == "due" and reminder.sent_at is None
    assert "SMTP" in reminder.outcome
    assert FakeSMTP.sent == []
    items = [i for i in worklist(session)["followups_due"]
             if i["inquiry_id"] == str(iid)]
    assert [i["kind"] for i in items] == ["reminder"]


@db
def test_d20_escalation_goes_to_the_manager_never_the_customer(
        client, session, monkeypatch):
    iid = sent_inquiry(client, session)
    customer = session.get(Inquiry, iid).sender_email
    escalation = touch(session, iid, "escalation")
    FakeSMTP.sent = []

    # without an escalation address: in-app only
    draft_followup_job(str(escalation.id))
    session.expire_all()
    escalation = session.get(FollowUp, escalation.id)
    assert escalation.status == "due" and "Eskalationsadresse" in \
        escalation.outcome
    assert FakeSMTP.sent == []
    assert [i["inquiry_id"] for i in worklist(session)["escalations"]
            ].count(str(iid)) == 1

    # misconfigured to the customer's own address: refused, in-app only
    iid2 = sent_inquiry(client, session)
    monkeypatch.setattr(settings, "escalation_email",
                        session.get(Inquiry, iid2).sender_email)
    FakeSMTP.sent = []
    draft_followup_job(str(touch(session, iid2, "escalation").id))
    assert FakeSMTP.sent == []
    assert "Kunde" in touch(session, iid2, "escalation").outcome
    with pytest.raises(mailer_mod.InternalRecipientRefused):
        mailer_mod.send_internal_email(customer, "x", "y")

    # configured: exactly one mail, to the Vertriebsleiter
    iid3 = sent_inquiry(client, session)
    monkeypatch.setattr(settings, "escalation_email", MANAGER)
    FakeSMTP.sent = []
    draft_followup_job(str(touch(session, iid3, "escalation").id))
    (mail,) = FakeSMTP.sent
    assert mail["To"] == MANAGER and mail["Subject"].startswith("Eskalation")
    assert touch(session, iid3, "escalation").recipient == MANAGER


@db
def test_internal_mail_is_at_most_once(client, session, monkeypatch):
    import app.workers.followup as worker
    iid = sent_inquiry(client, session)
    reminder = touch(session, iid, "reminder")
    FakeSMTP.sent = []
    real = worker.send_internal_email

    def delivered_then_exploded(*a, **k):
        real(*a, **k)
        raise RuntimeError("connection dropped after delivery")

    monkeypatch.setattr(worker, "send_internal_email",
                        delivered_then_exploded)
    with pytest.raises(RuntimeError):
        draft_followup_job(str(reminder.id))
    monkeypatch.setattr(worker, "send_internal_email", real)
    with pytest.raises(UnresolvedSend):
        draft_followup_job(str(reminder.id))       # the RQ retry
    assert len(FakeSMTP.sent) == 1
    session.expire_all()
    assert session.get(FollowUp, reminder.id).status == "sending"

    # still visible in-app, and a human resolves it
    (item,) = [i for i in worklist(session)["followups_due"]
               if i["followup_id"] == str(reminder.id)]
    assert "unklar" in item["note"]
    assert client.post(f"/followups/{reminder.id}/done").status_code == 200
    session.expire_all()
    done = session.get(FollowUp, reminder.id)
    assert done.status == "done" and done.outcome.endswith(REVIEWER)
    draft_followup_job(str(reminder.id))
    assert len(FakeSMTP.sent) == 1


@db
def test_internal_connect_failure_is_released_for_the_retry(
        client, session, monkeypatch):
    import app.workers.followup as worker
    iid = sent_inquiry(client, session)
    reminder = touch(session, iid, "reminder")
    FakeSMTP.sent = []
    real = worker.send_internal_email

    def refused(*a, **k):
        raise mailer_mod.MailerConnectFailed("connect: timeout")

    monkeypatch.setattr(worker, "send_internal_email", refused)
    with pytest.raises(mailer_mod.MailerConnectFailed):
        draft_followup_job(str(reminder.id))
    session.expire_all()
    assert session.get(FollowUp, reminder.id).status == "scheduled"
    monkeypatch.setattr(worker, "send_internal_email", real)
    draft_followup_job(str(reminder.id))
    assert len(FakeSMTP.sent) == 1
    session.expire_all()
    assert session.get(FollowUp, reminder.id).status == "due"


@db
def test_customer_touches_render_their_own_templates(client, session):
    iid = sent_inquiry(client, session)
    first, second = (touch(session, iid, "customer", 0),
                     touch(session, iid, "customer", 1))
    draft_followup_job(str(first.id))
    draft_followup_job(str(second.id))
    session.expire_all()
    assert session.get(FollowUp, first.id).draft_email.startswith(
        CUSTOMER_TEMPLATES["de"][1][:60])
    second_text = session.get(FollowUp, second.id).draft_email
    assert "EUR netto" in second_text                   # template 2
    assert "Nachverfolgung" not in second_text


@db
def test_legacy_fourth_customer_touch_is_cancelled_not_improvised(session):
    from decimal import Decimal
    inq = create_inquiry(session, actor="worker:t",
                         sender_email=f"l@{uuid.uuid4().hex[:6]}.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING, S.PRICING,
               S.IN_REVIEW):
        transition(session, inq, to, actor="worker:t")
    transition(session, inq, S.APPROVED, actor=REVIEWER)
    transition(session, inq, S.SENT, actor="worker:mailer")
    quote = Quote(inquiry_id=inq.id, version=1, status="sent",
                  total_net=Decimal("10.00"),
                  sent_at=datetime.now(timezone.utc))
    session.add(quote)
    session.flush()
    rows = [FollowUp(quote_id=quote.id, touch_no=n,
                     due_at=datetime.now(timezone.utc), status="scheduled")
            for n in (1, 2, 3, 4)]                # the old all-customer plan
    session.add_all(rows)
    session.commit()
    draft_followup_job(str(rows[3].id))
    session.expire_all()
    legacy = session.get(FollowUp, rows[3].id)
    assert legacy.status == "cancelled" and "Vorlage" in legacy.outcome
    assert legacy.draft_email is None


@db
def test_reply_cancels_internal_items_but_never_an_unresolved_send(
        client, session):
    iid = sent_inquiry(client, session)
    reminder = touch(session, iid, "reminder")
    draft_followup_job(str(reminder.id))             # -> due
    first_customer = touch(session, iid, "customer", 0)
    first_customer.status = "drafted"
    session.commit()
    move_to_sending = touch(session, iid, "customer", 1)
    move_to_sending.status = "sending"
    session.commit()

    out = session.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == iid)).scalars().first()
    reply = EmailMessage()
    reply["From"] = session.get(Inquiry, iid).sender_email
    reply["Subject"] = "AW: Angebot"
    reply["Message-ID"] = f"<{uuid.uuid4()}@kunde.example>"
    reply["In-Reply-To"] = out.message_id_header
    reply.set_content("Wir melden uns nächste Woche.")
    ingest_eml(session, reply.as_bytes())
    session.commit()
    status = {f.kind + str(f.touch_no): f.status
              for f in touches_of(session, iid)}
    assert status == {"reminder1": "cancelled", "customer2": "cancelled",
                      "customer3": "sending", "escalation4": "cancelled"}


@db
def test_internal_and_customer_actions_do_not_mix(client, session):
    iid = sent_inquiry(client, session)
    reminder = touch(session, iid, "reminder")
    customer = touch(session, iid, "customer", 0)
    # not yet due
    assert client.post(f"/followups/{reminder.id}/done").status_code == 409
    draft_followup_job(str(reminder.id))
    draft_followup_job(str(customer.id))
    assert client.post(f"/followups/{reminder.id}/approve"
                       ).status_code == 409
    assert client.patch(f"/followups/{reminder.id}",
                        json={"draft": "x"}).status_code == 409
    assert client.post(f"/followups/{customer.id}/done").status_code == 409
    assert send_followup_job(str(reminder.id)).endswith(
        "internal, not a customer send")
    # decline a customer draft: not sent, rest of the chain stays armed
    assert client.post(f"/followups/{customer.id}/dismiss"
                       ).status_code == 200
    session.expire_all()
    assert session.get(FollowUp, customer.id).status == "cancelled"
    assert touch(session, iid, "customer", 1).status == "scheduled"
    assert client.post(f"/followups/{reminder.id}/done").status_code == 200


@db
def test_followups_run_cli_fast_forwards_the_chain(client, session,
                                                   monkeypatch):
    """The operator re-arm / demo fast-forward runs the scheduler's own
    job: customer touches only ever become DRAFTS from here."""
    from zoneinfo import ZoneInfo

    from scripts.followups_run import main
    iid = sent_inquiry(client, session)
    monkeypatch.setattr(settings, "smtp_host", "")
    day6 =(datetime.now(ZoneInfo("Europe/Vienna")).date()
            + timedelta(days=6)).isoformat()

    assert main(["--inquiry", str(iid), "--as-of", day6, "--dry-run"]) == 0
    assert [f.status for f in touches_of(session, iid)] == ["scheduled"] * 4

    FakeSMTP.sent = []
    assert main(["--inquiry", str(iid), "--as-of", day6]) == 0
    touches = touches_of(session, iid)
    assert [f.status for f in touches] == [
        "due", "drafted", "scheduled", "scheduled"]
    assert "seit 3 Tagen" in touches[0].draft_email   # the planned day
    assert FakeSMTP.sent == []


# ================================================================ R4

@db
def test_bundle_carries_the_structured_gap_list(client, session):
    iid = reviewed_inquiry(
        session, family="kugelhahn",
        specs={"dn": 100, "pn": 40, "anschluss": "AG"},   # werkstoff absent
        confidence={"dn": 0.97, "pn": 0.6})
    bundle = client.get(f"/inquiries/{iid}/review").json()
    gaps = bundle["gaps"]
    assert {"line_no": 1, "field": "werkstoff", "label": "Werkstoff"} in \
        gaps["missing"]
    (verify,) = gaps["verify"]                      # DN100 outside 15..50
    assert verify["field"] == "dn" and verify["value"] == "100"
    (uncertain,) = gaps["uncertain"]
    assert uncertain["field"] == "pn" and uncertain["confidence"] == 0.6
    options = bundle["clarification_options"]
    assert options["rounds_used"] == 0 and options["rounds_max"] == 2
    preselected = {(o["field"], o["reason"]) for o in options["fields"]
                   if o["preselect"]}
    assert preselected == {("werkstoff", "fehlt"), ("dn", "prüfen"),
                           ("pn", "unsicher")}
    # quantity is a matrix row since it became required: offered once
    keys = [(o["line_no"], o["field"]) for o in options["fields"]]
    assert len(keys) == len(set(keys))
    assert ("temperatur" in {o["field"] for o in options["fields"]})


@db
def test_temperature_pairs_read_german_in_gaps_round_and_draft(
        client, session):
    """A (min, max) temperature pair used to fall into the generic list
    branch: 'None / 120' in the gap list, the round dialog, the stored
    round entry — and the drafting context the customer mail is written
    from. It reads 'max. 120 °C' everywhere, and edit_spec parses it."""
    from app.drafting import build_context
    from app.gap_check import load_matrix
    from app.review import labeled_matrix, report_from_entries
    iid = reviewed_inquiry(session, specs={
        "dn": 65, "pn": 16, "werkstoff": "GGG40", "anschluss": "wafer",
        "temperatur": [None, 120]},
        confidence={"dn": 0.97, "temperatur": 0.7})
    session.execute(text("UPDATE position SET uncertain=:u "
                         "WHERE inquiry_id=:i"),
                    {"u": '{"temperatur": 0.7}', "i": str(iid)})
    session.commit()
    bundle = client.get(f"/inquiries/{iid}/review").json()
    (uncertain,) = [g for g in bundle["gaps"]["uncertain"]
                    if g["field"] == "temperatur"]
    assert uncertain["value"] == "max. 120 °C"
    (option,) = [o for o in bundle["clarification_options"]["fields"]
                 if o["field"] == "temperatur"]
    assert option["value"] == "max. 120 °C" and option["preselect"]

    r = client.post(f"/inquiries/{iid}/request-clarification", json={
        "fields": [{"line_no": 1, "field": "temperatur"}]})
    assert r.status_code == 200, r.text
    session.expire_all()
    clarification = session.execute(select(Clarification).where(
        Clarification.inquiry_id == iid)).scalar_one()
    (entry,) = clarification.missing_fields
    assert entry["value"] == "max. 120 °C"
    report, _ = report_from_entries(clarification.missing_fields)
    positions = session.execute(select(Position).where(
        Position.inquiry_id == iid)).scalars().all()
    context = build_context(session, session.get(Inquiry, iid), report,
                            labeled_matrix(load_matrix(session), positions))
    (question,) = context["fragen"]
    assert question["art"] == "bestaetigen"
    assert question["genannter_wert"] == "max. 120 °C"


@db
def test_gap_list_follows_the_gap_engine(client, session):
    """The reviewer's gap list is the gap stage's own engine on stored
    data: a missing quantity is ONE gap (the matrix row and the column
    check never double up), an extraction-flagged field (position.
    uncertain — incl. one WITHOUT a confidence) shows as uncertain, and a
    position the gap stage identified by article number is not listed
    as missing its specs."""
    from app.models import InquiryEvent
    iid = reviewed_inquiry(session, specs={"dn": 65, "pn": 16},
                           confidence={"dn": 0.97}, quantity=None)
    position = session.execute(select(Position).where(
        Position.inquiry_id == iid)).scalars().one()
    position.uncertain = {"pn": None}
    session.commit()
    gaps = client.get(f"/inquiries/{iid}/review").json()["gaps"]
    missing = [(g["line_no"], g["field"]) for g in gaps["missing"]]
    assert missing.count((1, "quantity")) == 1
    assert (1, "werkstoff") in missing
    assert [(u["field"], u["confidence"]) for u in gaps["uncertain"]] == [
        ("pn", None)]
    # the gap stage recorded an article identification for line 1
    session.add(InquiryEvent(
        inquiry_id=iid, from_state="gap_check", to_state="gap_check",
        actor="worker:gap_check",
        detail={"identified_by_article": [{"line_no": 1,
                                           "article_no": "AK-65-16"}]}))
    session.commit()
    gaps = client.get(f"/inquiries/{iid}/review").json()["gaps"]
    missing = [(g["line_no"], g["field"]) for g in gaps["missing"]]
    assert missing == [(1, "quantity")]         # never the article's specs


@db
def test_parked_reasons_are_structured(client, session, monkeypatch):
    from app.workers.gap_check import run_gap_check
    inq = create_inquiry(session, actor="worker:t",
                         sender_email=f"p@{uuid.uuid4().hex[:6]}.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
        transition(session, inq, to, actor="worker:t")
    session.add(Position(inquiry_id=inq.id, line_no=1, quantity=2,
                         unit="Stk", product_family="kugelhahn",
                         specs={"dn": 15, "werkstoff": "1.4408",
                                "anschluss": "AG"}, confidence={}))
    for round_no in (1, 2):
        session.add(Clarification(inquiry_id=inq.id, round_no=round_no,
                                  missing_fields=[], status="answered"))
    session.commit()
    run_gap_check(str(inq.id))
    parked = client.get(f"/inquiries/{inq.id}/review").json()["parked"]
    assert parked["reason"] == "rounds_exhausted"
    assert parked["open_gaps"][0]["label"] == "Druckstufe (PN)"

    empty = create_inquiry(session, actor="worker:t",
                           sender_email=f"e@{uuid.uuid4().hex[:6]}.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
        transition(session, empty, to, actor="worker:t")
    session.commit()
    run_gap_check(str(empty.id))
    parked = client.get(f"/inquiries/{empty.id}/review").json()["parked"]
    assert parked["reason"] == "no_positions"


# ================================================================ R5

@db
def test_attachments_stream_safely(client, session, tmp_path):
    (tmp_path / "att").mkdir()
    (tmp_path / "att" / "a.pdf").write_bytes(b"%PDF-1.4\n%fake\n")
    (tmp_path / "att" / "b.html").write_bytes(
        b"<html><script>alert(1)</script></html>")
    inq = create_inquiry(session, actor="worker:t",
                         sender_email=f"a@{uuid.uuid4().hex[:6]}.example")
    session.add(InboundMessage(
        inquiry_id=inq.id, channel="email", subject="Anhänge",
        body_text="siehe Anhang", received_at=datetime.now(timezone.utc),
        attachments=[
            {"name": "Anfrage.pdf", "mime": "application/pdf",
             "uri": "att/a.pdf"},
            {"name": 'böse"\r\nX-Evil: 1.html', "mime": "text/html",
             "uri": "att/b.html"},
            {"name": "riesig.zip", "mime": "application/zip",
             "skipped": "size_cap"},
            {"name": "weg.pdf", "mime": "application/pdf",
             "uri": "att/gone.pdf"}]))
    session.commit()
    base = f"/inquiries/{inq.id}/attachments"

    assert TestClient(app).get(f"{base}/0").status_code == 401
    pdf = client.get(f"{base}/0")
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["content-disposition"].startswith("inline")
    assert pdf.content.startswith(b"%PDF")

    html = client.get(f"{base}/1")
    assert html.status_code == 200
    # the sender said text/html — never served as such, never inline
    assert html.headers["content-type"] == "application/octet-stream"
    assert html.headers["content-disposition"].startswith("attachment")
    assert html.headers["x-content-type-options"] == "nosniff"
    assert "\r" not in html.headers["content-disposition"]
    assert "X-Evil" not in html.headers

    assert client.get(f"{base}/2").status_code == 404   # never archived
    assert client.get(f"{base}/3").status_code == 404   # file missing
    assert client.get(f"{base}/99").status_code == 404

    bundle = client.get(f"/inquiries/{inq.id}/review").json()
    listed = bundle["messages"][0]["attachments"]
    assert [a["index"] for a in listed] == [0, 1, 2, 3]
    assert [a["available"] for a in listed] == [True, True, False, True]

    session.get(InboundMessage, session.execute(select(InboundMessage.id)
        .where(InboundMessage.inquiry_id == inq.id)).scalar_one()
    ).redacted_at = datetime.now(timezone.utc)
    session.commit()
    assert client.get(f"{base}/3").status_code == 410   # retention delete


def test_internal_kinds_are_the_non_customer_kinds():
    from app.models import FOLLOWUP_KINDS
    assert set(FOLLOWUP_KINDS) - {"customer"} == INTERNAL_KINDS


@db
def test_reviewer_round_needs_a_mailable_sender(client, session):
    """A phone-captured inquiry (no mail sender) that reached review
    cannot get a mailed clarification round: its draft could never be
    sent, and the inquiry would sit in awaiting_clarification behind it.
    Refused before the transition, with the phone guidance."""
    iid = reviewed_inquiry(session)
    session.get(Inquiry, iid).sender_email = None
    session.commit()
    r = client.post(f"/inquiries/{iid}/request-clarification",
                    json={"questions": ["Liefertermin fix?"]})
    assert r.status_code == 409 and "telefonisch" in r.json()["detail"]
    session.expire_all()
    assert session.get(Inquiry, iid).status == "in_review"
    assert not session.execute(select(Clarification).where(
        Clarification.inquiry_id == iid)).scalars().all()


@db
def test_parked_reference_without_positions_is_not_called_garbage(
        client, session):
    """'wie letztes Mal' parks with zero positions like an unreadable
    mail — but its reference resolved, so the panel says so instead of
    suggesting spam (the demo's scene 07)."""
    earlier = create_inquiry(session, actor="worker:t",
                             sender_email=f"e@{uuid.uuid4().hex[:6]}.example")
    empty = create_inquiry(session, actor="worker:t",
                           sender_email=f"e@{uuid.uuid4().hex[:6]}.example")
    empty.references_inquiry_id = earlier.id
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
        transition(session, empty, to, actor="worker:t")
    session.commit()
    from app.workers.gap_check import run_gap_check
    run_gap_check(str(empty.id))
    parked = client.get(f"/inquiries/{empty.id}/review").json()["parked"]
    assert parked["reason"] == "no_positions"
    assert parked["reference"] is True
    assert "früheres Angebot" in parked["label"]

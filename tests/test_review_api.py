"""The review loop's guarantees: every edit writes its correction in the
same transaction, edits re-match/re-price into a NEW quote version, the
approve click walks the human-only edge and sends the quote, outcomes
close the lifecycle. DB-backed; auto-skips without one."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

import app.mailer as mailer_mod
from app.auth import SESSION_COOKIE, make_session_token
from app.config import settings
from app.main import app
from app.models import Correction, Inquiry, Position, Quote
from app.state_machine import S, create_inquiry, transition
from app.workers.matching import run_matching
from app.workers.pricing import run_pricing

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")

REVIEWER = "chef@example.com"


class FakeSMTP:
    sent = []

    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): pass
    def login(self, *a): pass
    def send_message(self, msg): FakeSMTP.sent.append(msg)


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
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


def reviewed_inquiry(session, specs=None):
    """An inquiry at in_review with one matched+priced position."""
    inq = create_inquiry(
        session, actor="worker:test",
        sender_email=f"r@{uuid.uuid4().hex[:8]}-review.example")
    for to, actor in ((S.PARSING, "worker:test"),
                      (S.EXTRACTING, "worker:test"),
                      (S.GAP_CHECK, "worker:extraction"),  # staleness anchor
                      (S.MATCHING, "worker:test")):
        transition(session, inq, to, actor=actor)
    session.add(Position(
        inquiry_id=inq.id, line_no=1, quantity=5, unit="Stk",
        product_family="absperrklappe",
        free_text="5 Klappen DN65 PN16 GGG40",
        specs=specs or {"dn": 65, "pn": 16, "werkstoff": "GGG40",
                        "anschluss": "wafer"},
        confidence={"dn": 0.97}))
    session.commit()
    run_matching(str(inq.id))
    run_pricing(str(inq.id))
    return inq.id


def bundle(client, iid):
    r = client.get(f"/inquiries/{iid}/review")
    assert r.status_code == 200
    return r.json()


def test_bundle_shape(client, session):
    iid = reviewed_inquiry(session)
    b = bundle(client, iid)
    assert b["inquiry"]["status"] == "in_review"
    (pos,) = b["positions"]
    assert pos["specs"]["dn"] == 65
    assert pos["candidates"] and pos["candidates"][0]["chosen"]
    assert pos["line"]["line_total"] > 0
    assert b["quote"]["version"] == 1


def test_spec_edit_writes_correction_and_new_quote_version(client, session):
    iid = reviewed_inquiry(session)
    (pos,) = bundle(client, iid)["positions"]
    r = client.patch(f"/positions/{pos['id']}/specs",
                     json={"field": "dn", "value": "DN80"})
    assert r.status_code == 200 and r.json()["quote_version"] == 2

    b = bundle(client, iid)
    assert b["positions"][0]["specs"]["dn"] == 80        # normalized
    assert b["positions"][0]["confidence"]["dn"] == 1.0  # human said so
    chosen = next(c for c in b["positions"][0]["candidates"] if c["chosen"])
    assert chosen["article_no"] == "AK-80-16-GGG40"      # re-matched
    (corr,) = [c for c in b["corrections"] if c["field"] == "dn"]
    assert corr["old"] == "65" and corr["new"] == "80"
    assert corr["actor"] == REVIEWER


def test_spec_text_confirms_every_uncertain_reading_unchanged(client,
                                                            session):
    """Review find: the edit field started from the stored value joined
    with ' / ' — an uncertain Liefertermin ('2026-10-12 / 2026-10-18') or
    Anschluss read from 'Gewinde' ('AG / IG') came back as 422 'nicht
    interpretierbar', so click + OK could not confirm it. The bundle now
    carries the text that normalizes back to exactly the stored value."""
    specs = {"dn": 65, "pn": [10, 16], "werkstoff": ["GG20", "GG25"],
             "anschluss": ["AG", "IG"], "medium": "trinkwasser",
             "liefertermin": ["2026-10-12", "2026-10-18"],
             "temperatur": [None, 120]}
    iid = reviewed_inquiry(session, specs=specs)
    position = session.execute(select(Position).where(
        Position.inquiry_id == uuid.UUID(str(iid)))).scalars().one()
    position.uncertain = {field: 0.6 for field in specs}
    session.commit()
    (pos,) = bundle(client, iid)["positions"]
    assert pos["spec_text"]["liefertermin"] == "KW 42/2026"
    assert pos["spec_text"]["anschluss"] == "Gewinde"
    assert pos["spec_text"]["werkstoff"] == "Grauguss"
    for field in specs:
        r = client.patch(f"/positions/{pos['id']}/specs",
                         json={"field": field,
                               "value": pos["spec_text"][field]})
        assert r.status_code == 200, (field, r.json())
    (after,) = bundle(client, iid)["positions"]
    assert after["specs"] == specs and after["uncertain"] == {}
    rows = session.execute(select(Correction).where(
        Correction.inquiry_id == uuid.UUID(str(iid)))).scalars().all()
    assert sorted(r.field for r in rows) == sorted(specs)
    assert all(r.confirmed for r in rows), [
        (r.field, r.old_value, r.new_value) for r in rows]


def test_correction_list_shows_german_values_and_confirmations(client,
                                                               session):
    """Confirming the temperatur chip 'max. 90 °C' listed
    'position.temperatur: „[None, 90]" → „[None, 90]"' — the log's Python
    repr (a None in the German UI), and a confirmation shown as a
    correction although the KPIs never count it as one."""
    specs = {"dn": 65, "pn": 16, "werkstoff": "GGG40", "anschluss": "wafer",
             "temperatur": [None, 90],
             "liefertermin": ["2026-10-12", "2026-10-18"]}
    iid = reviewed_inquiry(session, specs=specs)
    (pos,) = bundle(client, iid)["positions"]
    assert client.patch(f"/positions/{pos['id']}/specs", json={
        "field": "temperatur", "value": "max. 90 °C"}).status_code == 200
    assert client.patch(f"/positions/{pos['id']}/specs", json={
        "field": "liefertermin", "value": "2026-10-20"}).status_code == 200

    corrections = {c["field"]: c for c in bundle(client, iid)["corrections"]}
    temp = corrections["temperatur"]
    assert (temp["old"], temp["new"]) == ("max. 90 °C", "max. 90 °C")
    assert temp["confirmed"] is True
    date = corrections["liefertermin"]
    assert date["old"] == "2026-10-12 – 2026-10-18"
    assert date["new"] == "2026-10-20"
    assert date["confirmed"] is False
    assert not any("None" in (c["old"] or "") + (c["new"] or "")
                   for c in corrections.values())

    # the log itself keeps str(value): the extraction worker's reviewer
    # chain compares re-reads against exactly that form
    row = session.execute(select(Correction).where(
        Correction.inquiry_id == uuid.UUID(str(iid)),
        Correction.field == "temperatur")).scalars().one()
    assert row.old_value == row.new_value == "[None, 90]"


def test_logged_display_leaves_non_list_values_alone():
    from app.review import logged_display
    assert logged_display("position", "dn", "65") == "65"
    assert logged_display("position", "werkstoff",
                          "['1.4404', '1.4408']") == "1.4404 / 1.4408"
    assert logged_display("position", "medium", "[Kaltwasser") == \
        "[Kaltwasser"
    assert logged_display("followup", "draft_email", "[1, 2]") == "[1, 2]"
    assert logged_display("position", "dn", None) is None


def test_uninterpretable_edit_is_rejected(client, session):
    iid = reviewed_inquiry(session)
    (pos,) = bundle(client, iid)["positions"]
    r = client.patch(f"/positions/{pos['id']}/specs",
                     json={"field": "dn", "value": "riesig"})
    assert r.status_code == 422
    assert not session.execute(select(Correction).where(
        Correction.inquiry_id == uuid.UUID(str(iid)))).scalars().all()


def test_choose_match_swaps_and_reprices(client, session):
    iid = reviewed_inquiry(session, specs={"dn": 65, "pn": 16})  # ambiguous
    b = bundle(client, iid)
    (pos,) = b["positions"]
    assert not any(c["chosen"] for c in pos["candidates"])  # open choice
    target = next(c for c in pos["candidates"]
                  if c["article_no"] == "AK-65-16-14408")
    r = client.post(f"/positions/{pos['id']}/choose-match",
                    json={"candidate_id": target["id"]})
    assert r.status_code == 200
    b2 = bundle(client, iid)
    chosen = next(c for c in b2["positions"][0]["candidates"] if c["chosen"])
    assert chosen["article_no"] == "AK-65-16-14408"
    assert any(c["field"] == "article_no" for c in b2["corrections"])
    assert b2["quote"]["version"] == 2


def test_line_override_records_and_versions(client, session):
    iid = reviewed_inquiry(session)
    (pos,) = bundle(client, iid)["positions"]
    r = client.patch(f"/quote-lines/{pos['line']['id']}",
                     json={"field": "discount_pct", "value": 5})
    assert r.status_code == 200 and r.json()["quote_version"] == 2
    b = bundle(client, iid)
    assert b["positions"][0]["line"]["discount_pct"] == 5
    assert b["positions"][0]["line"]["applied_rules"]["override"] == \
        {"discount_pct": 5}


def test_line_override_bounds_are_enforced(client, session):
    iid = reviewed_inquiry(session)
    (pos,) = bundle(client, iid)["positions"]
    line_id = pos["line"]["id"]
    for field, value in (("discount_pct", 150), ("discount_pct", -5),
                         ("unit_price", 0), ("unit_price", -10),
                         ("unit_price", "viel")):
        r = client.patch(f"/quote-lines/{line_id}",
                         json={"field": field, "value": value})
        assert r.status_code == 422, (field, value)


def test_approve_sends_quote_and_closes_lifecycle(client, session):
    iid = reviewed_inquiry(session)
    r = client.post(f"/inquiries/{iid}/approve")
    assert r.status_code == 200 and r.json()["status"] == "sent"
    assert len(FakeSMTP.sent) == 1
    msg = FakeSMTP.sent[0]
    body = msg.get_body(preferencelist=("plain",)).get_content()
    assert "Gesamtsumme netto" in body and "AK-65-16-GGG40" not in body
    (attachment,) = list(msg.iter_attachments())
    assert attachment.get_filename() == "Angebot_v1.pdf"
    assert attachment.get_content()[:4] == b"%PDF"

    session.expire_all()
    inq = session.get(Inquiry, uuid.UUID(str(iid)))
    assert inq.status == "sent"
    (quote,) = session.execute(select(Quote).where(
        Quote.inquiry_id == inq.id)).scalars().all()
    assert quote.status == "sent" and quote.sent_at is not None
    # the human gate rode the reviewer's login identity
    events = bundle(client, iid)["events"]
    approve_event = next(e for e in events if e["to"] == "approved")
    assert approve_event["actor"] == REVIEWER

    r2 = client.post(f"/inquiries/{iid}/outcome", json={"outcome": "won"})
    assert r2.status_code == 200 and r2.json()["status"] == "won"


def test_edits_locked_after_review(client, session):
    iid = reviewed_inquiry(session)
    client.post(f"/inquiries/{iid}/approve")
    (pos,) = bundle(client, iid)["positions"]
    r = client.patch(f"/positions/{pos['id']}/specs",
                     json={"field": "dn", "value": "DN80"})
    assert r.status_code == 409


def test_stale_message_flag(client, session):
    """A mail arriving after extraction must be impossible to miss."""
    from datetime import datetime, timezone

    from app.models import InboundMessage

    iid = reviewed_inquiry(session)
    assert bundle(client, iid)["stale_messages"] == 0
    session.add(InboundMessage(
        inquiry_id=iid, channel="email", sender_email="x@late.example",
        subject="Nachtrag", body_text="Bitte 3 Stück mehr!",
        received_at=datetime.now(timezone.utc)))
    session.commit()
    assert bundle(client, iid)["stale_messages"] == 1
    row = next(r for r in client.get("/inquiries").json()
               if r["id"] == str(iid))
    assert row["badges"]["stale_messages"] is True


def test_reply_to_a_sent_quote_is_not_an_unconsidered_message(client,
                                                              session):
    """Every customer reply to a SENT quote arrives after the extraction,
    so it raised 'wurden NICHT berücksichtigt. Bitte vor Freigabe prüfen'
    on a quote released long ago — right under the reply proposal that
    classified that very message. After the release a late message is a
    reply: surfaced only while no proposal covers it."""
    from datetime import datetime, timezone

    from app.models import InboundMessage, InquiryEvent

    iid = reviewed_inquiry(session)
    assert client.post(f"/inquiries/{iid}/approve").status_code == 200
    reply = InboundMessage(
        inquiry_id=iid, channel="email", sender_email="x@late.example",
        subject="AW: Ihr Angebot", body_text="Wir bestellen.",
        received_at=datetime.now(timezone.utc))
    session.add(reply)
    session.commit()

    def inbox_badges():
        return next(r for r in client.get("/inquiries").json()
                    if r["id"] == str(iid))["badges"]

    b = bundle(client, iid)
    assert b["inquiry"]["status"] == "sent"
    assert b["stale_messages"] == 0
    assert b["unclassified_replies"] == 1
    assert inbox_badges()["stale_messages"] is False
    assert inbox_badges()["reply_after_send"] is True

    # the reply proposal covers it from here on
    session.add(InquiryEvent(
        inquiry_id=iid, from_state="sent", to_state="sent",
        actor="worker:classify",
        detail={"reply_classification": {
            "inbound_message_id": str(reply.id), "label": "won",
            "confidence": 0.95, "proposal": "won"}}))
    session.commit()
    assert bundle(client, iid)["unclassified_replies"] == 0

    # decided: nothing is pending on the row any more
    assert client.post(f"/inquiries/{iid}/outcome",
                       json={"outcome": "won"}).status_code == 200
    b = bundle(client, iid)
    assert (b["stale_messages"], b["unclassified_replies"]) == (0, 0)
    assert inbox_badges()["stale_messages"] is False
    assert inbox_badges()["reply_after_send"] is False


def test_reject_from_review(client, session):
    iid = reviewed_inquiry(session)
    r = client.post(f"/inquiries/{iid}/reject",
                    json={"reason": "kein Bedarf"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"


def test_missing_body_keys_are_422_not_500(client):
    """A malformed client request must not be reported as a server fault:
    these handlers indexed required keys straight out of the body, so a
    KeyError surfaced as a 500 and buried real faults in the logs."""
    zero = "00000000-0000-0000-0000-000000000000"
    cases = [
        ("patch", f"/positions/{zero}/specs", {}, "field"),
        ("post", f"/positions/{zero}/choose-match", {}, "candidate_id"),
        ("patch", f"/quote-lines/{zero}", {"field": "unit_price"}, "value"),
        ("post", f"/inquiries/{zero}/outcome", {}, "outcome"),
    ]
    for method, path, body, missing in cases:
        response = getattr(client, method)(path, json=body)
        assert response.status_code == 422, (path, response.status_code)
        assert missing in response.json()["detail"]


def test_review_rematch_stays_on_the_pinned_batch(client, session):
    """Hard rule: matching always runs against ONE pinned batch. The
    review re-match used to re-resolve 'newest active batch', so an
    import activated mid-review silently mixed two catalog generations
    in one quote."""
    from app.models import CatalogImportBatch, CatalogProduct, MatchCandidate
    iid = reviewed_inquiry(session)
    (pos,) = bundle(client, iid)["positions"]
    position_id = uuid.UUID(pos["id"])

    # a NEWER active batch appears mid-review, carrying a different article
    decoy = CatalogImportBatch(
        source_filename=f"decoy-{uuid.uuid4().hex[:8]}.001", active=True)
    session.add(decoy)
    session.flush()
    session.add(CatalogProduct(
        import_batch_id=decoy.id, article_no="DECOY-100",
        name="Absperrklappe DN100 PN16 Sphäroguss",
        product_family="absperrklappe",
        attributes={"dn": 100, "pn": 16, "werkstoff": "GGG40",
                    "anschluss": "wafer"},
        list_price=__import__("decimal").Decimal("1.00")))
    session.commit()
    decoy_id = decoy.id

    try:
        response = client.patch(f"/positions/{position_id}/specs",
                                json={"field": "dn", "value": "DN 100"})
        assert response.status_code == 200
        session.expire_all()
        candidates = session.execute(select(MatchCandidate).where(
            MatchCandidate.position_id == position_id)).scalars().all()
        products = {session.get(CatalogProduct, c.product_id) for c in candidates}
        batches = {p.import_batch_id for p in products}
        assert decoy_id not in batches, "re-match drifted to the decoy batch"
    finally:
        session.rollback()
        session.execute(text("DELETE FROM catalog_product "
                             "WHERE import_batch_id=:b"), {"b": str(decoy_id)})
        session.execute(text("DELETE FROM catalog_import_batch WHERE id=:b"),
                        {"b": str(decoy_id)})
        session.commit()


def test_list_inquiries_empty_page_short_circuits_without_extra_queries():
    """An empty paginated inbox page must return [] after the single
    page query without touching Quote, InquiryEvent, InboundMessage, or
    worklist."""
    from app.main import list_inquiries

    class _EmptyResult:
        def scalars(self):
            return self

        def all(self):
            return []

    class _CountingSession:
        def __init__(self):
            self.calls = 0

        def execute(self, _stmt):
            self.calls += 1
            if self.calls == 1:
                return _EmptyResult()
            raise AssertionError("auxiliary query ran on an empty page")

    fake = _CountingSession()
    assert list_inquiries(limit=50, offset=999, session=fake,
                          reviewer="chef@example.com") == []
    assert fake.calls == 1


def test_list_inquiries_scopes_worklist_and_uses_latest_in_review_event(
        client, session, monkeypatch):
    """Inbox badges reflect the LATEST in_review event by created_at
    even when an older event is inserted later (heap order != time
    order), and worklist() is skipped when no sent inquiries appear on
    the fetched page."""
    from datetime import datetime, timedelta, timezone

    import app.followups as followups_mod
    from app.models import InquiryEvent

    iid = reviewed_inquiry(session)
    now = datetime.now(timezone.utc)
    # Insert newer 2-alert event FIRST, then an OLDER 0-alert event
    # SECOND so physical heap order disagrees with chronological order.
    session.add(InquiryEvent(
        inquiry_id=iid, from_state="pricing", to_state="in_review",
        actor="worker:pricing", created_at=now + timedelta(seconds=10),
        detail={"alerts": [{"kind": "floor"}, {"kind": "discount"}]}))
    session.flush()
    session.add(InquiryEvent(
        inquiry_id=iid, from_state="pricing", to_state="in_review",
        actor="worker:pricing", created_at=now - timedelta(hours=1),
        detail={"alerts": []}))
    session.commit()

    worklist_calls = []
    orig_worklist = followups_mod.worklist

    def _spy(sess, *args, **kwargs):
        worklist_calls.append(kwargs.get("inquiry_ids"))
        return orig_worklist(sess, *args, **kwargs)

    monkeypatch.setattr(followups_mod, "worklist", _spy)
    r = client.get("/inquiries?limit=1&offset=0")
    assert r.status_code == 200
    (row,) = r.json()
    assert row["id"] == str(iid)
    assert row["badges"]["alerts"] == 2
    # Page holds only one in_review inquiry (zero sent inquiries), so
    # worklist() must not be called at all.
    assert worklist_calls == []


def test_list_inquiries_and_worklist_positive_inquiry_ids_scoping(
        client, session, monkeypatch):
    """When a paginated page holds a sent inquiry while another sent
    inquiry exists off-page, list_inquiries passes ONLY the on-page
    sent IDs to worklist(); worklist(inquiry_ids=...) excludes off-page
    inquiries, handles empty lists, and tolerates a sent inquiry with
    no Quote row."""
    from datetime import datetime, timedelta, timezone

    import app.followups as followups_mod
    from app.models import FollowUp, Inquiry, Quote
    from app.state_machine import S, create_inquiry, transition

    sent_old = reviewed_inquiry(session)
    assert client.post(f"/inquiries/{sent_old}/approve").status_code == 200
    sent_new = reviewed_inquiry(session)
    assert client.post(f"/inquiries/{sent_new}/approve").status_code == 200

    # Ensure both have due follow-up items so worklist() returns entries
    past = datetime.now(timezone.utc) - timedelta(days=1)
    for iid in (sent_old, sent_new):
        q = session.execute(
            select(Quote).where(Quote.inquiry_id == iid)).scalars().first()
        session.add(FollowUp(
            quote_id=q.id, touch_no=99, kind="reminder", status="due",
            due_at=past))
    # Sent inquiry with NO Quote row exercises the `if quote_owner:` guard
    quoteless = create_inquiry(
        session, actor="worker:test", sender_email="noquote@example.at")
    for st in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING,
               S.PRICING, S.IN_REVIEW):
        transition(session, quoteless, st, "worker:test")
    transition(session, quoteless, S.APPROVED, REVIEWER)
    transition(session, quoteless, S.SENT, "worker:quoting")
    # Pin created_at so sent_new is strictly newest on page 1 (limit=1)
    session.get(Inquiry, sent_old).created_at = past - timedelta(hours=2)
    session.get(Inquiry, quoteless.id).created_at = past - timedelta(hours=1)
    session.get(Inquiry, sent_new).created_at = datetime.now(timezone.utc)
    session.commit()

    # Direct worklist() scoping checks
    empty_wl = followups_mod.worklist(session, inquiry_ids=[])
    assert empty_wl["followups_due"] == [] and empty_wl["escalations"] == []

    scoped_wl = followups_mod.worklist(session, inquiry_ids=[sent_new])
    due_ids = {item["inquiry_id"] for item in scoped_wl["followups_due"]}
    assert due_ids == {str(sent_new)}
    assert str(sent_old) not in due_ids

    quoteless_wl = followups_mod.worklist(session, inquiry_ids=[quoteless.id])
    assert quoteless_wl["followups_due"] == []

    # Paginated inbox passes ONLY [sent_new] to worklist()
    worklist_calls = []
    orig_worklist = followups_mod.worklist

    def _spy(sess, *args, **kwargs):
        worklist_calls.append(kwargs.get("inquiry_ids"))
        return orig_worklist(sess, *args, **kwargs)

    monkeypatch.setattr(followups_mod, "worklist", _spy)
    r = client.get("/inquiries?limit=1&offset=0")
    assert r.status_code == 200
    (row,) = r.json()
    assert row["id"] == str(sent_new)
    assert row["badges"]["followup_due"] is True
    assert worklist_calls == [[sent_new]]

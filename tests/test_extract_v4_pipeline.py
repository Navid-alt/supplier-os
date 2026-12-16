"""Contract v4 + confidence gating + temperature exclusion through the
real pipeline stages, DB-backed with a STUBBED model (the live model is
qualified by evals.run, never by the suite). Auto-skips without a DB.

Pinned here:
  - extraction stores temperatur as a [min, max] pair, the delivery
    address as verbatim + parsed parts on the inquiry, and every stated
    low-confidence field in position.uncertain + the event detail;
  - an older contract (v3 result) never erases a stored address;
  - a low-confidence field is NOT a gap (gap_check rides on to matching)
    but the matcher leaves the unique hit OPEN with a named reason;
  - a reviewer correction clears the flag and the re-match auto-chooses;
  - a temperature-EXCLUDED candidate is listed but never priced;
  - the DSGVO scrub removes the delivery address with the free text.
"""

import json
import pathlib
import uuid
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

import app.workers.extraction as extraction_worker
from app.auth import SESSION_COOKIE, make_session_token
from app.config import Settings, settings
from app.extraction import (
    ExtractedAddress,
    ExtractedPosition,
    ExtractedPositionV4,
    ExtractionResult,
    ExtractionResultV4,
)
from app.intake import ingest_eml
from app.main import app
from app.models import (
    Inquiry,
    InquiryEvent,
    MatchCandidate,
    Position,
    QuoteLine,
)
from app.state_machine import S, create_inquiry, transition

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

ROOT = pathlib.Path(__file__).resolve().parent.parent
REVIEWER = "chef@example.com"
db = pytest.mark.skipif(not DB, reason="no database reachable")


# ------------------------------------------------------------ X1 (no DB)

def test_default_extract_pack_is_a_qualified_live_pack():
    """The worker extracts with settings.extract_prompt_version. Its CODE
    default (a deployment without an override) must be a pack that was
    scored LIVE at 100% with nothing invented — v1 had been the default
    long after v3 qualified."""
    default = Settings.model_fields["extract_prompt_version"].default
    packs = sorted((ROOT / "prompts" / "extract").glob(f"*/v{default}.md"))
    assert packs, f"no prompt pack for default v{default}"
    scores = json.loads((ROOT / "evals" / "scores.json").read_text("utf-8"))
    for pack in packs:
        key = f"extract/{pack.parent.name}/v{default}"
        entry = scores.get(key)
        assert entry is not None, key
        assert entry.get("mode", "live") == "live", key
        assert entry["overall"] == 1.0, (key, entry["overall"])
        assert entry.get("hallucinated", 0) == 0, key
        assert (entry.get("positions") or {}).get("hallucinated", 0) == 0
        for field_name, tally in entry["fields"].items():
            got, total = tally.split("/")
            assert got == total, (key, field_name, tally)


# ------------------------------------------------------------ fixtures

@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    c = TestClient(app)
    c.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
    return c


def make_inquiry(session, body="Anfrage"):
    msg = EmailMessage()
    msg["From"] = f"e@{uuid.uuid4().hex[:8]}-v4.example"
    msg["Subject"] = "Anfrage"
    msg["Message-ID"] = f"<{uuid.uuid4()}@v4.example>"
    msg.set_content(body)
    result = ingest_eml(session, msg.as_bytes())
    session.commit()
    return result.inquiry_id


def run_extraction(session, iid, result, monkeypatch):
    monkeypatch.setattr(extraction_worker, "extract",
                        lambda *a, **k: result)
    from app.workers.parsing import parse_inquiry
    parse_inquiry(str(iid))
    extraction_worker.extract_inquiry(str(iid))
    session.expire_all()


V4_RESULT = ExtractionResultV4(
    references_previous=False,
    positions=[ExtractedPositionV4(
        line_no=1, quantity="4 Stk", product_family="absperrklappe",
        source_text="4 Stk Absperrklappe DN150 PN16 GGG40, max. 90 °C",
        specs={"dn": "DN150", "pn": "PN16", "werkstoff": "GGG40",
               "temperatur": "max. 90 °C"},
        confidence={"dn": 0.98, "pn": 0.97, "werkstoff": 0.62,
                    "temperatur": 0.95})],
    lieferadresse=ExtractedAddress(
        text="Baustelle Nord, Industriestraße 14, 4600 Wels, Österreich",
        confidence=0.93),
)


# ------------------------------------------------------------ extraction

@db
def test_v4_extraction_stores_pair_address_and_uncertain(env, monkeypatch):
    iid = make_inquiry(env)
    run_extraction(env, iid, V4_RESULT, monkeypatch)

    (pos,) = env.execute(select(Position).where(
        Position.inquiry_id == iid)).scalars().all()
    assert pos.specs["temperatur"] == [None, 90]         # pair, JSONB list
    assert pos.specs["werkstoff"] == "GGG40"             # still STATED
    assert pos.uncertain == {"werkstoff": 0.62}          # ...but flagged
    inquiry = env.get(Inquiry, iid)
    assert inquiry.delivery_address["strasse"] == "Industriestraße 14"
    assert inquiry.delivery_address["plz"] == "4600"
    assert inquiry.delivery_address["land"] == "AT"
    assert inquiry.delivery_address["zusatz"] == "Baustelle Nord"
    assert inquiry.delivery_address["confidence"] == 0.93
    assert inquiry.delivery_address["unsicher"] is False
    event = env.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.to_state == "gap_check")).scalars().one()
    assert event.detail["uncertain_fields"] == [
        {"line_no": 1, "field": "werkstoff", "confidence": 0.62}]
    assert event.detail["confidence_threshold"] == 0.85
    assert event.detail["delivery_address"] == {"parsed": True,
                                                "unsicher": False}


@db
def test_stated_field_without_confidence_counts_as_uncertain(env,
                                                             monkeypatch):
    iid = make_inquiry(env)
    result = ExtractionResultV4(positions=[ExtractedPositionV4(
        line_no=1, quantity="2 Stk", product_family="kugelhahn",
        specs={"dn": "DN25", "pn": "PN40"}, confidence={"dn": 0.99})])
    run_extraction(env, iid, result, monkeypatch)
    (pos,) = env.execute(select(Position).where(
        Position.inquiry_id == iid)).scalars().all()
    assert pos.uncertain == {"pn": None}


@db
def test_older_contract_never_erases_a_stored_address(env, monkeypatch):
    iid = make_inquiry(env)
    run_extraction(env, iid, V4_RESULT, monkeypatch)
    inquiry = env.get(Inquiry, iid)
    kept = dict(inquiry.delivery_address)
    # re-extraction with a v3 result (pack rolled back): address untouched
    transition(env, inquiry, S.AWAITING_CLARIFICATION, actor="worker:test")
    transition(env, inquiry, S.EXTRACTING, actor="worker:test")
    env.commit()
    v3 = ExtractionResult(positions=[ExtractedPosition(
        line_no=1, quantity="4 Stk", product_family="absperrklappe",
        specs={"dn": "DN150"}, confidence={"dn": 0.99})])
    monkeypatch.setattr(extraction_worker, "extract", lambda *a, **k: v3)
    extraction_worker.extract_inquiry(str(iid))
    env.expire_all()
    assert env.get(Inquiry, iid).delivery_address == kept


# ------------------------------------------------------------ gap + match

def _at_matching(session, specs, uncertain, family="absperrklappe"):
    inq = create_inquiry(session, actor="worker:test",
                         sender_email=f"m@{uuid.uuid4().hex[:8]}-v4.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
        transition(session, inq, to, actor="worker:test")
    session.add(Position(
        inquiry_id=inq.id, line_no=1, quantity=4, unit="Stk",
        product_family=family, free_text="4 Stk Absperrklappe",
        specs=specs, confidence={k: 0.99 for k in specs},
        uncertain=uncertain))
    session.commit()
    return inq.id


@db
def test_uncertain_field_is_no_gap_but_blocks_auto_choice(env):
    from app.workers.gap_check import run_gap_check
    from app.workers.matching import run_matching

    iid = _at_matching(env, {"dn": 150, "pn": 16, "werkstoff": "GGG40"},
                       {"werkstoff": 0.62})
    run_gap_check(str(iid))
    env.expire_all()
    assert env.get(Inquiry, iid).status == "matching"      # never asked
    run_matching(str(iid))
    env.expire_all()
    (pos,) = env.execute(select(Position).where(
        Position.inquiry_id == iid)).scalars().all()
    cands = env.execute(select(MatchCandidate).where(
        MatchCandidate.position_id == pos.id)).scalars().all()
    assert len(cands) == 1 and not cands[0].chosen
    assert "unsicher erkannt: werkstoff (0,62)" in cands[0].reasoning
    event = env.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.to_state == "pricing")).scalars().one()
    assert event.detail["uncertain_open"] == [1]
    assert event.detail["auto_matched"] == 0


@db
def test_reviewer_confirmation_clears_flag_and_rematch_chooses(env, client):
    from app.workers.matching import run_matching
    from app.workers.pricing import run_pricing

    iid = _at_matching(env, {"dn": 150, "pn": 16, "werkstoff": "GGG40"},
                       {"werkstoff": 0.62})
    inquiry = env.get(Inquiry, iid)
    transition(env, inquiry, S.MATCHING, actor="worker:test")
    env.commit()
    run_matching(str(iid))
    run_pricing(str(iid))

    review = client.get(f"/inquiries/{iid}/review").json()
    (pos,) = review["positions"]
    assert pos["uncertain"] == {"werkstoff": 0.62}
    assert not any(c["chosen"] for c in pos["candidates"])
    # the reviewer re-submits the SAME value: that is the confirmation
    r = client.patch(f"/positions/{pos['id']}/specs",
                     json={"field": "werkstoff", "value": "GGG40"})
    assert r.status_code == 200
    (pos,) = client.get(f"/inquiries/{iid}/review").json()["positions"]
    assert pos["uncertain"] == {}
    chosen = [c for c in pos["candidates"] if c["chosen"]]
    assert [c["article_no"] for c in chosen] == ["AK-150-16-GGG40"]


@db
def test_excluded_candidate_is_listed_never_priced(env):
    from app.workers.matching import run_matching
    from app.workers.pricing import run_pricing

    # seed Absperrklappen are rated T-max 120 °C
    iid = _at_matching(env, {"dn": 200, "pn": 16, "werkstoff": "1.4408",
                             "temperatur": [None, 130]}, {})
    inquiry = env.get(Inquiry, iid)
    transition(env, inquiry, S.MATCHING, actor="worker:test")
    env.commit()
    run_matching(str(iid))
    run_pricing(str(iid))
    env.expire_all()
    (pos,) = env.execute(select(Position).where(
        Position.inquiry_id == iid)).scalars().all()
    cands = env.execute(select(MatchCandidate).where(
        MatchCandidate.position_id == pos.id)).scalars().all()
    excluded = [c for c in cands if c.layer == "ausgeschlossen"]
    assert excluded and not any(c.chosen for c in cands)
    assert "T-max 120 °C < 130 °C ✗" in excluded[0].reasoning
    lines = env.execute(select(QuoteLine).join(
        Position, QuoteLine.position_id == Position.id).where(
        Position.inquiry_id == iid)).scalars().all()
    assert lines == []                                   # never priced
    event = env.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.to_state == "pricing")).scalars().one()
    assert event.detail["unmatched"] == 1
    assert event.detail["excluded_candidates"] == len(excluded)


@db
def test_article_number_only_position_rides_through_without_questions(env):
    """'6 Stk Absperrklappe Art.-Nr. AK-80-16-GGG40' states no DN/PN/
    Werkstoff: the gap stage must not ask for them (the article names
    them), and the matcher's article layer chooses that article."""
    from app.workers.gap_check import run_gap_check
    from app.workers.matching import run_matching

    inq = create_inquiry(env, actor="worker:test",
                         sender_email=f"a@{uuid.uuid4().hex[:8]}-v4.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
        transition(env, inq, to, actor="worker:test")
    env.add(Position(
        inquiry_id=inq.id, line_no=1, quantity=6, unit="Stk",
        product_family="absperrklappe",
        free_text="6 Stk Absperrklappe Art.-Nr. AK-80-16-GGG40",
        specs={}, confidence={}, uncertain={}))
    env.commit()
    iid = inq.id
    run_gap_check(str(iid))
    env.expire_all()
    assert env.get(Inquiry, iid).status == "matching"
    event = env.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.to_state == "matching")).scalars().one()
    assert event.detail["identified_by_article"] == [
        {"line_no": 1, "article_no": "AK-80-16-GGG40"}]
    run_matching(str(iid))
    env.expire_all()
    (pos,) = env.execute(select(Position).where(
        Position.inquiry_id == iid)).scalars().all()
    (cand,) = env.execute(select(MatchCandidate).where(
        MatchCandidate.position_id == pos.id)).scalars().all()
    assert cand.chosen and cand.layer == "artikelnummer"
    assert "Artikelnummer AK-80-16-GGG40 exakt ✓" in cand.reasoning


@db
def test_reviewer_temperature_edit_stores_pair_and_rematches(env, client):
    """The excluded DN200 line: the reviewer learns the real maximum is
    110 °C and edits it — stored as the canonical pair, re-matched, the
    product becomes the unique rated choice."""
    from app.workers.matching import run_matching
    from app.workers.pricing import run_pricing

    iid = _at_matching(env, {"dn": 200, "pn": 16, "werkstoff": "1.4408",
                             "anschluss": "wafer",
                             "temperatur": [None, 130]}, {})
    transition(env, env.get(Inquiry, iid), S.MATCHING, actor="worker:test")
    env.commit()
    run_matching(str(iid))
    run_pricing(str(iid))
    (pos,) = client.get(f"/inquiries/{iid}/review").json()["positions"]
    assert pos["line"] is None                       # excluded: unpriced
    r = client.patch(f"/positions/{pos['id']}/specs",
                     json={"field": "temperatur", "value": "max. 110 °C"})
    assert r.status_code == 200
    (pos,) = client.get(f"/inquiries/{iid}/review").json()["positions"]
    assert pos["specs"]["temperatur"] == [None, 110]
    (chosen,) = [c for c in pos["candidates"] if c["chosen"]]
    assert chosen["article_no"] == "AK-200-16-14408"
    assert "T-max 120 °C ≥ 110 °C ✓" in chosen["reasoning"]
    assert pos["line"] is not None


def test_draft_context_renders_the_temperature_pair():
    """The qualified draft pack never saw a raw [null, 120]; it gets
    German text, every other field passes through untouched."""
    from app.drafting import _angaben
    assert _angaben({"dn": 50, "temperatur": [None, 120],
                     "liefertermin": ["2026-10-26", "2026-11-01"]}) == {
        "dn": 50, "temperatur": "max. 120 °C",
        "liefertermin": ["2026-10-26", "2026-11-01"]}


# ------------------------------------------------------------ DSGVO

@db
def test_purge_scrubs_the_delivery_address(env, monkeypatch):
    from app.redaction import purge_inquiry

    iid = make_inquiry(env)
    run_extraction(env, iid, V4_RESULT, monkeypatch)
    stats = purge_inquiry(env, iid)
    env.commit()
    env.expire_all()
    assert env.get(Inquiry, iid).delivery_address is None
    assert stats["delivery_address"] == 1

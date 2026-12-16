"""Regression pins for the tender-desk bulletproofing review (2026-08-05):
failure VISIBILITY (a failed day/source/record must escalate, a legitimate
gap must not), containment (one poison record never takes down its
batch), parser correctness on the exact repro inputs the review confirmed,
and the security bounds on document acquisition."""

import io
import json
import zipfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import text

from app.config import settings
from app.tenders import awards, doee, kerndaten, ted
from app.tenders.documents import _is_dtvp_host
from app.tenders.gaeb90 import parse_gaeb90
from app.tenders.lv import detect_format, harvest, parse_gaeb_xml
from app.tenders.onlv import parse_onlv
from app.tenders.relevance import score_notice

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False


def _response(status=200, content=b"", url="http://x.test/"):
    return httpx.Response(status, content=content,
                          request=httpx.Request("GET", url))


# ------------------------------------------------------- DÖE visibility

class _DoeeClient:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, params=None, **kw):
        self.calls.append(params["pubDay"])
        return self.handler(params["pubDay"])


def _day_zip(*rows):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notice.csv", "\n".join([
            "noticeIdentifier,noticeVersion,procedureIdentifier,"
            "procedureLegalBasis,formType,noticeType,publicationDate",
            *rows]) + "\n")
        archive.writestr("purpose.csv",
                         "noticeIdentifier,noticeVersion,lotIdentifier,"
                         "mainNature,title,estimatedValue,"
                         "estimatedValueCurrency\n")
    return buffer.getvalue()


def test_doee_failed_day_escalates_but_empty_day_does_not(monkeypatch):
    monkeypatch.setattr(doee.time, "sleep", lambda s: None)
    since = date.today() - timedelta(days=3)

    def handler(day):
        if day == since.isoformat():
            return _response(503)                   # outage -> failure
        if day == (since + timedelta(days=1)).isoformat():
            return _response(404)                   # weekend -> fine
        if day == (since + timedelta(days=2)).isoformat():
            return _response(200, b"not a zip")     # junk -> failure
        return _response(200, _day_zip())

    failures = []
    records = doee.fetch(since, client=_DoeeClient(handler),
                         failures=failures)
    assert records == []
    assert len(failures) == 2                       # 503 day + junk day
    assert any("503" in f for f in failures)
    assert not any("404" in f for f in failures)    # no-data is not error


def test_doee_backs_off_on_429(monkeypatch):
    sleeps = []
    monkeypatch.setattr(doee.time, "sleep", sleeps.append)
    since = date.today() - timedelta(days=1)
    client = _DoeeClient(lambda day: _response(429))
    failures = []
    doee.fetch(since, client=client, failures=failures)
    assert len(client.calls) == 4                   # 1 + 3 retries
    assert sleeps                                   # escalating waits
    assert failures and "429" in failures[0]


def test_doee_missing_notice_csv_is_a_format_failure():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("renamed.csv", "x\n")
    with pytest.raises(ValueError, match="notice.csv"):
        doee.parse_export(buffer.getvalue(), date(2026, 8, 1))


def test_doee_wild_and_naive_dates_and_estimated_value():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notice.csv", "\n".join([
            "noticeIdentifier,noticeVersion,formType,publicationDate",
            "a-1,01,competition,0001-01-01T00:00:00Z",   # year-1 wild
            "b-1,01,competition,2026-07-28T22:00:00",    # naive
        ]) + "\n")
        archive.writestr("purpose.csv", "\n".join([
            "noticeIdentifier,noticeVersion,lotIdentifier,mainNature,"
            "title,estimatedValue,estimatedValueCurrency",
            "a-1,01,,supplies,Ventile,14000000,EUR",
            "b-1,01,,supplies,Schieber,,",
        ]) + "\n")
    records = doee.parse_export(buffer.getvalue(), date(2026, 7, 28))
    wild, naive = records
    assert wild["publication_date"] is None          # guarded, no crash
    assert naive["publication_date"].tzinfo is not None   # Berlin local
    assert wild["estimated_value"] == Decimal("14000000")
    assert wild["currency"] == "EUR"
    assert naive["estimated_value"] is None


# --------------------------------------------------------- TED parsing

def test_ted_earliest_lot_deadline_regression():
    """The fixed bug (index-0 masked earlier closes) had no pin."""
    notice = {"deadline-receipt-tender-date-lot":
              ["2026-09-15+02:00", "2026-08-01+02:00", "junk"],
              "deadline-receipt-tender-time-lot":
              ["10:00:00", "12:00:00", "09:00:00"]}
    deadline = ted._deadline(notice)
    assert deadline.day == 1 and deadline.month == 8
    assert deadline.hour == 12                       # lot's own time


def test_ted_one_malformed_notice_never_kills_the_window(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={
            "notices": [{"publication-number": "1",
                         "form-type": "competition"},
                        {"no-publication-number": True},
                        {"publication-number": "2",
                         "form-type": "dir-awa-pre"}],
            "totalNoticeCount": 3})
    client = httpx.Client(
        transport=httpx.MockTransport(handler))
    records = ted.fetch(date(2026, 8, 1), client=client)
    assert [r["source_notice_id"] for r in records] == ["1", "2"]
    # dir-awa-pre = a named winner -> result (award side), not 'other'
    assert records[1]["notice_type"] == "result"


def test_ted_mixed_nature_is_deterministic_and_lists_become_scalars():
    record = ted.to_record({
        "publication-number": "77",
        "contract-nature": ["works", "supplies", "works"],
        "estimated-value-proc": ["123456.78"],
        "estimated-value-cur-proc": ["EUR"],
        "buyer-country": ["POL"],
        "procedure-identifier": ["proc-9"],
    })
    assert record["contract_nature"] == "supplies"   # priority, not order
    assert record["estimated_value"] == Decimal("123456.78")
    assert record["currency"] == "EUR"
    assert record["buyer_country"] is None           # never fabricated
    assert record["procedure_id"] == "proc-9"


def test_ted_build_query_rejects_unmapped_alpha2():
    with pytest.raises(ValueError, match="alpha-3"):
        ted.build_query(date(2026, 8, 1), ["IT"], ["4213"])
    assert "ITA" in ted.build_query(date(2026, 8, 1), ["ITA"], ["4213"])


# --------------------------------------------------- kerndaten mapping

def _kd(root_name, body=""):
    return (f'<{root_name} xmlns="http://www.brz.gv.at/eproc/kd/2018/12">'
            f'{body}</{root_name}>')


def test_kd_family_is_content_based_never_ziffer_guessed():
    """Measured on the real archive: KD_7_1_Z1 (78/78) are live
    competitions; KD_8_1_Z4 (13/13) name a CONTRACTOR (ex-ante
    direct-award transparency). The ziffer table alone guessed both."""
    competition = kerndaten.parse_record(_kd(
        "KD_7_1_Z1",
        "<PROCEDURE><DATETIME_RECEIPT_TENDERS>2026-09-01T10:00:00"
        "</DATETIME_RECEIPT_TENDERS></PROCEDURE>"), "x:1", "http://x")
    assert competition["notice_type"] == "competition"
    ex_ante = kerndaten.parse_record(_kd(
        "KD_8_1_Z4",
        "<AWARD_CONTRACT><CONTRACTOR><OFFICIALNAME>Fa. X</OFFICIALNAME>"
        "</CONTRACTOR></AWARD_CONTRACT>"), "x:2", "http://x")
    assert ex_ante["notice_type"] == "result"
    plain = kerndaten.parse_record(_kd("KD_8_1_Z1"), "x:3", "http://x")
    assert plain["notice_type"] == "planning"        # table breaks ties


def test_kerndaten_packed_cpv_codes_are_split():
    record = kerndaten.parse_record(_kd(
        "KD_8_1_Z2",
        "<OBJECT_CONTRACT><CPV_MAIN>"
        '<CPV_CODE CODE=" 48000000-8, 42131260-5; 42130000"/>'
        "</CPV_MAIN></OBJECT_CONTRACT>"), "x:4", "http://x")
    assert record["cpv_codes"] == ["48000000-8", "42131260-5", "42130000"]
    relevance = score_notice(None, record["cpv_codes"], None, None)
    assert "42131260" in relevance.reasons           # niche code visible


def test_kerndaten_amendment_refetch_and_empty_discovery(monkeypatch):
    monkeypatch.setattr(kerndaten.time, "sleep", lambda s: None)
    kdq = (b'<?xml version="1.0"?>'
           b'<kdq xmlns="http://www.brz.gv.at/eproc/kdq/20180626">'
           b'<item id="a" lastmod="2026-08-01T12:00:00">'
           b"<url>http://kdq.test/r/a</url></item></kdq>")
    record = _kd("KD_8_1_Z2").encode()

    class Client:
        def __init__(self):
            self.fetched = []

        def get(self, url, **kw):
            if "data.gv.at" in url:
                return _response(200, json.dumps({"result": {"results": [
                    {"distributions": [{"access_url":
                                        ["http://kdq.test/k.xml"]}]}]}}
                                                 ).encode())
            if url.endswith("k.xml"):
                return _response(200, kdq)
            self.fetched.append(url)
            return _response(200, record)

    # marker BEFORE lastmod -> the amendment is fetched as base@lastmod
    client = Client()
    known = {"kdq.test:a": datetime(2026, 7, 1, tzinfo=timezone.utc)}
    records = kerndaten.fetch(known_ids=known, client=client)
    assert client.fetched and records
    assert records[0]["source_notice_id"] == \
        "kdq.test:a@2026-08-01T12:00:00"
    # marker AFTER lastmod -> untouched
    client = Client()
    known = {"kdq.test:a": datetime(2026, 8, 2, tzinfo=timezone.utc)}
    assert kerndaten.fetch(known_ids=known, client=client) == []
    assert client.fetched == []
    # a set keeps the legacy skip-only semantics
    client = Client()
    assert kerndaten.fetch(known_ids={"kdq.test:a"}, client=client) == []

    class EmptyCatalog:
        def get(self, url, **kw):
            return _response(200, json.dumps(
                {"result": {"results": []}}).encode())

    with pytest.raises(RuntimeError, match="no KDQs"):
        kerndaten.fetch(known_ids=set(), client=EmptyCatalog())


# ------------------------------------------------------------- awards

def test_award_duration_bounds_and_week_units():
    assert awards._duration_months(999, "MONTH") is None   # placeholder
    assert awards._duration_months(9999, "MON") is None
    assert awards._duration_months(-4, "MONTH") is None
    assert awards._duration_months(26, "WEEK") == 6
    assert awards._duration_months(4, "JAHR") == 48
    computed, basis = awards.compute_expiry(
        datetime(2026, 1, 1, tzinfo=timezone.utc), None, 48)
    assert basis == "berechnet" and computed.year == 2030


def test_ted_award_winner_decision_date_arrays():
    payload = {"winner-name": {"deu": ["Fa. A"]},
               "winner-decision-date":
               ["2026-03-01+01:00", "2026-05-01+02:00"]}
    award = awards._from_ted(payload)[0]
    assert award["award_date"].month == 5            # latest lot decides


# ------------------------------------------------------- harvest & LV

def test_harvest_gehaeuse_dotted_werkstoffnummer_stays_scalar():
    """The confirmed wrong-material auto-match repro: [.;] split cut
    '1.0619' apart, the clause lost its material, and the trim's
    1.4408 pooled in disjunctively."""
    result = harvest("Absperrklappe DN150 PN16",
                     "Gehäuse 1.0619, Scheibe 1.4408, weichdichtend.")
    assert result["specs"]["werkstoff"] == "1.0619"


def test_harvest_dn_slash_pn_notation_and_ranges():
    ok = harvest("Absperrklappe DN80/PN16 GGG40", None)
    assert ok["specs"]["dn"] == 80 and ok["specs"]["pn"] == 16
    compound = harvest("Anbohrschelle DN100-Rohr PN16", None)
    assert compound["specs"]["dn"] == 100
    ranged = harvest("Reduzierstück DN100-DN65", None)
    assert "dn" not in ranged["specs"]
    assert "DN-Bereich" in ranged["reasons"]


def test_harvest_pn_spacing_never_false_flags_ambiguity():
    result = harvest("Schieber PN 10/16, Deckelschrauben PN10", None)
    assert result["specs"]["pn"] == [10, 16]         # same statement


def test_harvest_ambiguous_short_anschluss_blocks_long_text():
    result = harvest("Armatur Flansch/Gewindemuffe DN50",
                     "Serie mit Flanschanschluss nach EN 1092.")
    assert "anschluss" not in result["specs"]
    assert "Anschluss mehrdeutig" in result["reasons"]


def test_detect_format_is_root_based():
    assert detect_format(b'<?xml version="1.0"?><GAEB><Award/></GAEB>',
                         "x.x83") == "gaeb-xml"
    assert detect_format(
        b'<?xml version="1.0"?>'
        b'<onlv xmlns="http://www.oenorm.at/schema/A2063/2021-03-01"/>',
        "x.onlv") == "onlv"
    # A2063 FAMILY sibling: a Leistungsbuch is NOT an LV (real .onlb
    # ingested as ~19k junk positions)
    assert detect_format(
        b'<?xml version="1.0"?>'
        b'<onlb xmlns="http://www.oenorm.at/schema/A2063/2021-03-01"/>',
        "x.onlb") is None
    # an onlv that MENTIONS GAEB in its head must not flip format
    assert detect_format(
        b'<?xml version="1.0"?><!-- konvertiert aus GAEB -->'
        b'<onlv xmlns="urn:a2063"/>', "x.onlv") == "onlv"
    html = b"<html><body>Login</body></html>"
    assert detect_format(html, "lv.d83") is None
    assert detect_format(html, "lv.onlv") is None    # root check, not name


def test_gaeb_xml_qty_tbd_flag():
    xml = (b'<GAEB><BoQ><BoQBody><BoQCtgy RNoPart="1"><BoQBody>'
           b'<Itemlist><Item RNoPart="10"><QtyTBD>Yes</QtyTBD>'
           b"<QU>St</QU><Description><OutlineText><TextOutlTxt>"
           b"Kugelhahn DN25</TextOutlTxt></OutlineText></Description>"
           b"</Item></Itemlist></BoQBody></BoQCtgy></BoQBody></BoQ></GAEB>")
    position = parse_gaeb_xml(xml)[0]
    assert position["quantity_open"] is True
    assert position["quantity"] is None


# ------------------------------------------------------------- GAEB 90

def _g90_line(record, payload, number):
    return (record + payload).ljust(74)[:74] + f"{number:06d}"


def test_gaeb90_posart_flags_non_firm_positions():
    payload = "\n".join([
        _g90_line("21", " 1 1  10 ANN" + " " * 9 + "00000040000Stck", 1),
        _g90_line("25", "Absperrklappe DN100 Alternativ", 2),
        _g90_line("21", " 1 1  20 NEN" + " " * 9 + "00000010000Stck", 3),
        _g90_line("25", "Kugelhahn DN25 Bedarf", 4),
        _g90_line("21", " 1 1  30 NNN" + " " * 9 + "00000005000Stck", 5),
        _g90_line("25", "Schieber DN50", 6),
    ]).encode("cp850")
    positions = parse_gaeb90(payload)
    assert positions[0]["pos_kind"] == "Alternativposition"
    assert positions[1]["pos_kind"] == "Bedarfsposition"
    assert positions[2]["pos_kind"] is None          # NNN = firm


def test_gaeb90_cr_only_terminators_parse():
    payload = "\r".join([
        _g90_line("21", " 1 1  10 NNN" + " " * 9 + "00000040000Stck", 1),
        _g90_line("25", "Kugelhahn DN25 PN40", 2),
    ]).encode("cp850")
    positions = parse_gaeb90(payload)
    assert len(positions) == 1
    assert positions[0]["short_text"] == "Kugelhahn DN25 PN40"


def test_gaeb90_unterbeschreibung_is_marked_not_silent():
    payload = "\n".join([
        _g90_line("21", " 1 1  10 NNN" + " " * 9 + "00000040000Stck", 1),
        _g90_line("25", "Absperrschieber DN100", 2),
        _g90_line("24", " 1 1  10", 3),
        _g90_line("25", "Zubehörsatz", 4),
    ]).encode("cp850")
    positions = parse_gaeb90(payload)
    assert len(positions) == 1
    assert positions[0].get("has_unterbeschreibung") is True


# ---------------------------------------------------------------- ONLV

def test_onlv_wahl_and_eventualposition_flags():
    xml = """<?xml version="1.0"?>
<onlv xmlns="http://www.oenorm.at/schema/A2063/2021-03-01">
 <ausschreibungs-lv><gliederung-lg><lg-liste><lg nr="06"><ulg-liste>
  <ulg nr="01"><positionen>
   <grundtextnr nr="01"><ungeteilteposition mfv="">
    <pos-eigenschaften>
     <stichwort>Absperrschieber DN100</stichwort>
     <einheit>Stk</einheit><lvmenge>4.00</lvmenge>
     <pzzv><eventualposition/></pzzv>
    </pos-eigenschaften>
   </ungeteilteposition></grundtextnr>
   <grundtextnr nr="02"><ungeteilteposition mfv="">
    <pos-eigenschaften>
     <stichwort>Kugelhahn DN25</stichwort>
     <einheit>Stk</einheit><lvmenge>2.00</lvmenge>
     <pzzv><normalposition/></pzzv>
    </pos-eigenschaften>
   </ungeteilteposition></grundtextnr>
  </positionen></ulg>
 </ulg-liste></lg></lg-liste></gliederung-lg></ausschreibungs-lv></onlv>"""
    positions = parse_onlv(xml.encode())
    assert positions[0]["pos_kind"] == "Eventualposition"
    assert positions[1]["pos_kind"] is None


# ---------------------------------------------------------- relevance

def test_relevance_score_is_clamped_to_zero_floor():
    relevance = score_notice("Löschfahrzeug", [], "works", None)
    assert relevance.score == 0.0                    # not negative


# ----------------------------------------------------------- documents

def test_dtvp_host_check_rejects_spoofs():
    assert _is_dtvp_host("https://www.dtvp.de/Satellite/x/documents")
    assert _is_dtvp_host("https://dtvp.de/x/documents")
    assert not _is_dtvp_host("https://evil.example/dtvp.de/documents")
    assert not _is_dtvp_host("https://notdtvp.de/documents")
    assert not _is_dtvp_host("https://dtvp.de.evil.example/documents")


# ------------------------------------------------- DB-backed guarantees

pytestmark_db = pytest.mark.skipif(not DB, reason="no database reachable")


@pytest.fixture()
def session(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    s = SessionLocal()
    yield s
    s.rollback()
    from app.models import TenderAward, TenderDocument, TenderNotice, TenderPosition
    ids = [r.id for r in s.query(TenderNotice).filter(
        TenderNotice.source_notice_id.like("hardtest-%"))]
    if ids:
        s.query(TenderPosition).filter(
            TenderPosition.notice_id.in_(ids)).delete(
            synchronize_session=False)
        s.query(TenderDocument).filter(
            TenderDocument.notice_id.in_(ids)).delete(
            synchronize_session=False)
        s.query(TenderAward).filter(
            TenderAward.notice_id.in_(ids)).delete(
            synchronize_session=False)
        s.query(TenderNotice).filter(TenderNotice.id.in_(ids)).delete(
            synchronize_session=False)
    s.commit()
    s.close()


def _record(**overrides):
    base = {
        "source": "kerndaten",
        "source_notice_id": "hardtest-001",
        "notice_type": "competition",
        "title": "Lieferung von Absperrschiebern",
        "buyer_name": "Stadtwerke Test",
        "cpv_codes": ["42131260"],
        "contract_nature": "supplies",
        "publication_date": datetime(2026, 7, 30, tzinfo=timezone.utc),
        "legal_basis": "USB",
        "source_url": "https://kdq.test/r/1",
        "raw_payload": "<KD_8_1_Z2/>",
        "raw_suffix": "xml",
    }
    base.update(overrides)
    return base


@pytestmark_db
def test_legal_basis_and_source_url_are_persisted(session):
    from app.tenders.store import ingest
    notice, created = ingest(session, _record())
    assert created
    assert notice.legal_basis == "USB"
    assert notice.source_url == "https://kdq.test/r/1"


@pytestmark_db
def test_amendment_with_identical_payload_is_a_noop(session):
    from app.tenders.store import ingest
    base, _ = ingest(session, _record())
    session.flush()
    same, created = ingest(session, _record(
        source_notice_id="hardtest-001@2026-08-01T12:00:00"))
    assert not created and same.id == base.id        # phantom re-stamp
    amended, created = ingest(session, _record(
        source_notice_id="hardtest-001@2026-08-02T12:00:00",
        raw_payload="<KD_8_1_Z2><CHANGED/></KD_8_1_Z2>"))
    assert created and amended.id != base.id         # real amendment


@pytestmark_db
def test_poll_contains_poison_records_and_still_escalates(
        session, monkeypatch):
    from app.models import TenderNotice
    from app.tenders import poll as poll_mod
    good = _record(source="doee", source_notice_id="hardtest-good",
                   raw_payload="{}", raw_suffix="json")
    poison = _record(source="doee", source_notice_id="hardtest-poison",
                     raw_payload="{}", raw_suffix="json",
                     currency="EURO-TOO-LONG")       # String(3) overflow
    monkeypatch.setattr(poll_mod.doee, "fetch",
                        lambda since, failures=None: [poison, good])
    with pytest.raises(RuntimeError, match="records failed"):
        poll_mod.poll(sources=["doee"])
    s = SessionLocal()
    try:
        assert s.query(TenderNotice).filter_by(
            source_notice_id="hardtest-good").count() == 1
        assert s.query(TenderNotice).filter_by(
            source_notice_id="hardtest-poison").count() == 0
    finally:
        s.query(TenderNotice).filter(
            TenderNotice.source_notice_id.like("hardtest-%")).delete(
            synchronize_session=False)
        s.commit()
        s.close()


@pytestmark_db
def test_award_rows_never_duplicate_across_twins_and_amendments(session):
    from app.models import TenderAward
    from app.tenders.awards import ingest_awards
    from app.tenders.store import ingest
    # real shape: AWARD_CONTRACT wraps AWARDED_CONTRACT (contractors
    # live in the inner block)
    kd_result = ("<KD_8_2_Z1><AWARD_CONTRACT><AWARDED_CONTRACT>"
                 "<CONTRACTOR><OFFICIALNAME>Fa. Wasser GmbH"
                 "</OFFICIALNAME></CONTRACTOR>"
                 "</AWARDED_CONTRACT></AWARD_CONTRACT></KD_8_2_Z1>")
    first, _ = ingest(session, _record(
        source_notice_id="hardtest-aw1", notice_type="result",
        raw_payload=kd_result))
    session.flush()
    record = {"source": "kerndaten", "notice_type": "result",
              "raw_payload": kd_result}
    assert ingest_awards(session, first, record) == 1
    assert ingest_awards(session, first, record) == 0   # idempotent
    # the amendment sibling must not re-register the same contract
    amendment, _ = ingest(session, _record(
        source_notice_id="hardtest-aw1@2026-08-02T09:00:00",
        notice_type="result",
        raw_payload=kd_result + "<!-- amended -->"))
    session.flush()
    assert ingest_awards(session, amendment, record) == 0
    assert session.query(TenderAward).filter(
        TenderAward.winner_key == "fa. wasser gmbh").count() == 1


@pytestmark_db
def test_collect_links_transient_ted_failure_leaves_no_marker(session):
    from app.models import TenderDocument
    from app.tenders.documents import collect_links
    from app.tenders.store import ingest
    notice, _ = ingest(session, _record(
        source="ted", source_notice_id="hardtest-ted1",
        raw_payload=json.dumps(
            {"links": {"xml": {"MUL": "http://ted.test/x.xml"}}}),
        raw_suffix="json"))
    session.commit()

    import app.tenders.documents as documents_mod
    original_sleep = documents_mod.time.sleep
    documents_mod.time.sleep = lambda s: None
    try:
        with _mock_client(lambda req: httpx.Response(503)) as client:
            collect_links(session, client=client)
    finally:
        documents_mod.time.sleep = original_sleep
    rows = session.query(TenderDocument).filter_by(
        notice_id=notice.id).all()
    assert rows == []                # NO permanent 'none' marker


@pytestmark_db
def test_collect_links_reads_an_archived_ted_eforms_without_fetching(
        session):
    """A TED notice whose eForms XML is archived already (the backfill,
    or the demo story ingested from its XML without a search hit) has its
    links right there. Without a raw JSON archive it used to print
    'unreadable, retried later' on every run and hold a slot in the
    selection window forever."""
    from app.models import TenderDocument
    from app.tenders.documents import _archive_eforms, collect_links
    from app.tenders.store import ingest
    notice, _ = ingest(session, _record(
        source="ted", source_notice_id="hardtest-ted-archived",
        raw_payload=None))
    assert notice.relevant and notice.raw_ref is None
    _archive_eforms(notice, (
        b'<ContractNotice xmlns:cac="urn:cac" xmlns:cbc="urn:cbc">'
        b'<cac:CallForTendersDocumentReference><cbc:ID>1</cbc:ID>'
        b'<cac:Attachment><cac:ExternalReference>'
        b'<cbc:URI>https://vergabe.test/unterlagen/4711</cbc:URI>'
        b'</cac:ExternalReference></cac:Attachment>'
        b'</cac:CallForTendersDocumentReference></ContractNotice>'))
    session.commit()

    fetched = []

    def _record_handler(request):
        fetched.append(str(request.url))
        return httpx.Response(503)

    import app.tenders.documents as documents_mod
    original_sleep = documents_mod.time.sleep
    documents_mod.time.sleep = lambda s: None
    try:
        with _mock_client(_record_handler) as client:
            collect_links(session, client=client, limit=10_000)
    finally:
        documents_mod.time.sleep = original_sleep
    rows = session.query(TenderDocument).filter_by(
        notice_id=notice.id).all()
    assert [(r.kind, r.url) for r in rows] == [
        ("link", "https://vergabe.test/unterlagen/4711")]
    assert not any("4711" in url for url in fetched)


@pytestmark_db
def test_download_junk_html_marks_link_and_saves_no_file(session):
    from app.models import TenderDocument
    from app.tenders.documents import download_direct
    from app.tenders.store import ingest
    notice, _ = ingest(session, _record(
        source_notice_id="hardtest-dl1"))
    session.add(TenderDocument(
        notice_id=notice.id, kind="link",
        url="https://portal.test/unterlagen/lv.d83"))
    session.commit()

    class HtmlAnswer:
        def stream(self, method, url, **kw):
            return httpx.Client(transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200, content=b"<html>Login</html>"))
            ).stream(method, url)

    import app.tenders.documents as documents_mod
    original_sleep = documents_mod.time.sleep
    documents_mod.time.sleep = lambda s: None
    try:
        stats = download_direct(session, client=HtmlAnswer())
    finally:
        documents_mod.time.sleep = original_sleep
    assert stats["junk"] == 1 and stats["files"] == 0
    link = session.query(TenderDocument).filter_by(
        notice_id=notice.id, kind="link").one()
    assert link.fetched_at is not None               # terminal attempt
    assert "kein LV-Format" in link.note
    assert session.query(TenderDocument).filter_by(
        notice_id=notice.id, kind="file").count() == 0


def test_entity_expansion_is_refused_at_every_xml_entry_point():
    """Measured 2026-08-24: ElementTree already refuses EXTERNAL
    entities (no XXE file disclosure), but INTERNAL expansion works — a
    four-level ten-fold nest inflated ~200 bytes into 10 KB, and each
    further level multiplies by ten. The feeds are public
    infrastructure plus buyer-portal LV files, so a corrupt publication
    could exhaust a worker on memory alone. No format we parse uses a
    DTD (0 of 5,313 XML files in the repo and archive carry one)."""
    import xml.etree.ElementTree as ET

    from app.tenders import safexml

    bomb = (b'<?xml version="1.0"?>\n'
            b'<!DOCTYPE r [<!ENTITY a "AAAAAAAAAA">'
            b'<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>\n'
            b'<r>&b;</r>')
    with pytest.raises(ET.ParseError):
        safexml.fromstring(bomb)

    # legitimate documents are untouched, bytes and str alike
    assert safexml.fromstring(
        b'<?xml version="1.0"?><GAEB><Award/></GAEB>').tag == "GAEB"
    assert safexml.fromstring("<a><b/></a>").tag == "a"


def test_safexml_refuses_utf16_and_comment_padded_dtds_and_allows_cdata():
    """Chunked Expat prolog gate catches UTF-16 DTDs (with or without
    BOM) and DTDs pushed past 8 KiB of prolog comments, while allowing
    legitimate UTF-16 XML and CDATA containing '<!DOCTYPE'."""
    import xml.etree.ElementTree as ET

    from app.tenders import safexml

    dtd_xml = (
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE r [<!ENTITY a "AAAA">]>\n'
        '<r>&a;</r>'
    )
    # UTF-8, UTF-8-BOM, UTF-16-LE/BE with BOM, and BOM-less UTF-16-LE/BE
    variants = [
        dtd_xml.encode("utf-8"),
        dtd_xml.encode("utf-8-sig"),
        dtd_xml.encode("utf-16"),
        b"\xff\xfe" + dtd_xml.encode("utf-16-le"),
        b"\xfe\xff" + dtd_xml.encode("utf-16-be"),
        dtd_xml.encode("utf-16-le"),
        dtd_xml.encode("utf-16-be"),
    ]
    for payload in variants:
        with pytest.raises(safexml.UnsafeXml):
            safexml.fromstring(payload)

    # >8 KiB of prolog comments before <!DOCTYPE must still be caught,
    # including when <!DOCTYPE itself straddles the 8192-byte chunk edge
    padded = (
        b'<?xml version="1.0"?>\n'
        + b"<!-- " + (b"x" * 10_000) + b" -->\n"
        + b'<!DOCTYPE r [<!ENTITY a "AAAA">]>\n<r>&a;</r>'
    )
    with pytest.raises(safexml.UnsafeXml):
        safexml.fromstring(padded)

    prefix = b'<?xml version="1.0"?><!-- '
    # Place "<!DOC" before byte 8192 and "TYPE" after byte 8192
    pad_len = 8192 - len(prefix) - len(b" -->") - 5
    straddling = prefix + (b"y" * pad_len) + b" --><!DOCTYPE r><r/>"
    assert straddling[8187:8196] == b"<!DOCTYPE"
    with pytest.raises(safexml.UnsafeXml):
        safexml.fromstring(straddling)
    with pytest.raises(safexml.UnsafeXml):
        safexml.fromstring(bytearray(straddling))

    # Lowercase <!doctype is malformed XML 1.0 -> standard ParseError,
    # not UnsafeXml; empty input also raises standard ParseError
    with pytest.raises(ET.ParseError) as exc_lc:
        safexml.fromstring(b"<!doctype html><html></html>")
    assert not isinstance(exc_lc.value, safexml.UnsafeXml)

    with pytest.raises(ET.ParseError) as exc_empty:
        safexml.fromstring(b"")
    assert not isinstance(exc_empty.value, safexml.UnsafeXml)

    # CDATA containing <!DOCTYPE text is NOT a DTD (no false positive)
    cdata = b'<?xml version="1.0"?><doc><![CDATA[<!DOCTYPE html>]]></doc>'
    root = safexml.fromstring(cdata)
    assert root.tag == "doc" and "<!DOCTYPE html>" in (root.text or "")

    # Legitimate UTF-16 documents (Austrian Kerndaten style) still parse
    valid_u16 = '<?xml version="1.0" encoding="UTF-16"?><Notice><Id>1</Id></Notice>'
    assert safexml.fromstring(valid_u16.encode("utf-16")).tag == "Notice"
    assert safexml.fromstring(
        b"\xfe\xff" + valid_u16.encode("utf-16-be")).tag == "Notice"


def test_every_tender_xml_parse_site_uses_the_gate():
    """A new parse site added with a bare ET.fromstring would silently
    reopen the hole — this is the pin that notices."""
    import pathlib

    tenders = pathlib.Path(__file__).resolve().parent.parent / "app" / "tenders"
    offenders = []
    for module in sorted(tenders.glob("*.py")):
        if module.name == "safexml.py":
            continue
        if "ET.fromstring" in module.read_text(encoding="utf-8"):
            offenders.append(module.name)
    assert offenders == [], f"bare ET.fromstring in: {offenders}"


def test_zip_unpack_is_bounded_in_count_and_total_volume(tmp_path,
                                                         monkeypatch):
    """Per-member size was capped but the archive as a whole was not:
    unlimited LV members meant one 250 MB download could write
    cap x members to disk — the classic decompression bomb."""
    import io
    import zipfile

    from app.config import settings
    from app.tenders import documents as docs

    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(docs, "MAX_LV_MEMBERS", 3)
    monkeypatch.setattr(docs, "MAX_ZIP_MEMBERS", 10)

    saved_files = []
    monkeypatch.setattr(
        docs, "_save_file",
        lambda session, notice_id, url, name, data, fmt, note:
            saved_files.append(name)
            or type("Doc", (), {"fmt": None})())

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for i in range(20):
            archive.writestr(f"pos{i}.x83", b"<GAEB/>")

    docs._unpack_zip(None, None, "https://x/z.zip", buffer.getvalue())
    assert len(saved_files) == 3            # LV cap held


def _mock_client(handler):
    """download_direct streams via client.stream; a MockTransport client
    answers it exactly like the network would."""
    return httpx.Client(transport=httpx.MockTransport(handler))


def _no_sleep(monkeypatch):
    import app.tenders.documents as documents_mod
    monkeypatch.setattr(documents_mod.time, "sleep", lambda s: None)


@pytestmark_db
def test_download_marks_dead_and_non_candidate_links_terminal(session,
                                                              monkeypatch):
    """Three shapes that each held a window slot FOREVER: a query-string
    LV URL the SQL prefilter picks but the stripped-URL guard rejects
    (bare `continue`, no marker), and a 404 that was treated as
    transient. A 503 must stay retryable."""
    from app.models import TenderDocument
    from app.tenders.documents import download_direct
    from app.tenders.store import ingest

    _no_sleep(monkeypatch)
    notice, _ = ingest(session, _record(source_notice_id="hardtest-dl2"))
    urls = {"query": "https://portal.test/download?file=Leistungsverzeichnis.d83",
            "gone": "https://portal.test/gone/lv.d83",
            "busy": "https://portal.test/busy/lv.d83"}
    for url in urls.values():
        session.add(TenderDocument(notice_id=notice.id, kind="link", url=url))
    session.commit()

    requested = []

    def handler(request):
        requested.append(str(request.url))
        if "/gone/" in str(request.url):
            return httpx.Response(404)
        return httpx.Response(503)

    for _ in range(2):
        download_direct(session, client=_mock_client(handler))
    links = {d.url: d for d in session.query(TenderDocument).filter_by(
        notice_id=notice.id, kind="link")}
    assert links[urls["query"]].fetched_at is not None
    assert "kein direkt abrufbarer" in links[urls["query"]].note
    assert links[urls["gone"]].fetched_at is not None
    assert "HTTP 404" in links[urls["gone"]].note
    assert links[urls["busy"]].fetched_at is None        # transient
    assert requested.count(urls["gone"]) == 1            # not re-requested
    assert not any("download?file" in u for u in requested)


@pytestmark_db
def test_dtvp_zip_is_fetched_even_when_the_notice_already_has_a_file(
        session, monkeypatch):
    """'any file of the notice = done' let a direct LV (or an ingest_lv
    row) saved first satisfy the DTVP link, so the ZIP's criteria PDFs —
    the only input of the T5a criteria feed — were never fetched."""
    import io
    import zipfile

    from app.models import TenderDocument
    from app.tenders.documents import download_direct
    from app.tenders.store import ingest

    _no_sleep(monkeypatch)
    notice, _ = ingest(session, _record(source_notice_id="hardtest-dtvp1"))
    session.add(TenderDocument(notice_id=notice.id, kind="file",
                               url="manual://ingest_lv", note="manuell"))
    page_url = "https://www.dtvp.de/Satellite/notice/CXP4/documents"
    session.add(TenderDocument(notice_id=notice.id, kind="link",
                               url=page_url))
    session.commit()

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("Teilnahmebedingungen.pdf", b"%PDF-1.4 minimal")

    def handler(request):
        if str(request.url).endswith("/documents"):
            return httpx.Response(200, content=(
                b'<a href="/Satellite/public/Vergabeunterlagen_CXP4.zip">'
                b'ZIP</a>'))
        return httpx.Response(200, content=archive.getvalue())

    download_direct(session, client=_mock_client(handler))
    files = session.query(TenderDocument).filter_by(
        notice_id=notice.id, kind="file").all()
    assert any(f.filename == "Vergabeunterlagen.zip" for f in files)
    assert any(f.fmt == "pdf" for f in files)    # criteria PDF extracted


def test_bounded_get_forwards_params_and_enforces_cap():
    """_bounded_get must forward query params and reject oversized streams."""
    from app.tenders.documents import _bounded_get

    seen = []

    def handler(request):
        seen.append((str(request.url), dict(request.url.params)))
        return httpx.Response(
            200, content=b"0123456789", headers={"content-type": "application/xml"}
        )

    with _mock_client(handler) as client:
        data, ctype = _bounded_get(
            client,
            "https://example.test/exports",
            cap=10,
            params={"pubDay": "2026-08-01", "format": "eforms.zip"},
        )
        assert data == b"0123456789"
        assert ctype == "application/xml"
        assert seen[0][1] == {"pubDay": "2026-08-01", "format": "eforms.zip"}

        with pytest.raises(ValueError, match="cap"):
            _bounded_get(client, "https://example.test/exports", cap=9)


def test_eforms_archive_ref_handles_at_eforms_and_ted():
    """Shared helper selects raw_ref for at_eforms and eforms_ref otherwise."""
    from types import SimpleNamespace

    from app.tenders.documents import eforms_archive_ref

    assert eforms_archive_ref(SimpleNamespace(
        source="at_eforms", eforms_ref=None, raw_ref="raw/at.xml"
    )) == "raw/at.xml"
    assert eforms_archive_ref(SimpleNamespace(
        source="ted", eforms_ref="eforms/t.xml", raw_ref="raw/t.json"
    )) == "eforms/t.xml"
    assert eforms_archive_ref(SimpleNamespace(
        source="ted", eforms_ref=None, raw_ref="raw/t.json"
    )) is None


def test_file_sha256_streams_across_chunk_boundaries(tmp_path):
    """Chunked SHA-256 must match hashlib.sha256 across >64 KB payloads."""
    import hashlib

    from app.tenders.documents import _SHA256_CHUNK_BYTES, _file_sha256

    payload = (b"supplier-os-chunked-hash-" * (_SHA256_CHUNK_BYTES // 10))
    target = tmp_path / "sample.bin"
    target.write_bytes(payload)
    assert _file_sha256(target) == hashlib.sha256(payload).digest()


@pytestmark_db
def test_rawstore_files_discarded_on_rollback(session):
    """Rolling back after _archive_eforms or _save_file leaves no orphan file."""
    from app import rawstore
    from app.tenders.documents import _archive_eforms, _save_file
    from app.tenders.store import ingest

    notice, _ = ingest(session, _record(source_notice_id="hardtest-orphan1"))
    session.commit()

    _archive_eforms(notice, b"<ContractNotice/>", session=session)
    eforms_path = rawstore.resolve(notice.eforms_ref)
    assert eforms_path is not None and eforms_path.exists()

    doc = _save_file(
        session, notice.id, "https://portal.test/lv.d83", "lv.d83",
        b"8000010000", "application/octet-stream", "test",
    )
    doc_path = rawstore.resolve(doc.local_path)
    assert doc_path is not None and doc_path.exists()

    session.rollback()
    assert not eforms_path.exists()
    assert not doc_path.exists()

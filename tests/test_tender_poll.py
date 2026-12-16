"""The tender radar's operational guarantees, review-hardened: poll()
contains per-source failures and isolates commits; the daily chain
re-arms exactly once even when the poll dies; the kerndaten fetch skips
known items BEFORE fetching, honors the cap loudly, survives UTF-16 and
maps the Sektoren (KD_7) dialect; TED pagination/backoff/timedOut; and
the /tenders endpoint's auth gate and shape."""

import json
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import settings
from app.tenders import kerndaten, ted

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False


# ------------------------------------------------------------- poll()

@pytest.mark.skipif(not DB, reason="no database reachable")
def test_poll_contains_source_failure_and_commits_the_rest(
        tmp_path, monkeypatch):
    from app.models import TenderNotice
    from app.tenders import poll as poll_mod

    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(poll_mod.ted, "fetch",
                        lambda since: (_ for _ in ()).throw(
                            RuntimeError("ted down")))
    monkeypatch.setattr(poll_mod.doee, "fetch",
                        lambda since, failures=None: [{
                            "source": "doee",
                            "source_notice_id": "polltest-1",
                            "title": "Lieferung von Absperrschiebern",
                            "cpv_codes": ["42131260"],
                            "contract_nature": "supplies",
                            "raw_payload": "{}",
                        }])
    with pytest.raises(RuntimeError, match="ted down"):
        poll_mod.poll(sources=["ted", "doee"])
    session = SessionLocal()
    try:
        row = session.query(TenderNotice).filter_by(
            source_notice_id="polltest-1").one()   # doee committed anyway
        assert row.relevant
    finally:
        session.query(TenderNotice).filter_by(
            source_notice_id="polltest-1").delete()
        session.commit()
        session.close()


# ------------------------------------------------------- chain re-arm

def test_chain_rearms_exactly_once_even_when_poll_dies(monkeypatch):
    import app.workers.queue as q
    import app.workers.tenders as wt

    calls = []
    monkeypatch.setattr(settings, "tender_sources", "ted")
    monkeypatch.setattr(wt, "_already_armed", lambda: False)
    monkeypatch.setattr(q, "enqueue_at",
                        lambda *a, **k: calls.append(a) or None)
    import app.tenders.poll as poll_mod
    monkeypatch.setattr(poll_mod, "poll",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        wt.tender_poll_job()
    assert len(calls) == 1                    # armed despite the failure

    calls.clear()
    monkeypatch.setattr(wt, "_already_armed", lambda: True)
    monkeypatch.setattr(poll_mod, "poll", dict)
    wt.tender_poll_job()
    assert calls == []                        # guard prevents duplicates

    monkeypatch.setattr(wt, "_already_armed", lambda: False)
    monkeypatch.setattr(settings, "tender_sources", "")
    wt.tender_poll_job()
    assert calls == []                        # dormant config never re-arms


# ------------------------------------------------- kerndaten fetch

KDQ_XML = """<?xml version="1.0" encoding="UTF-8"?>
<kdq xmlns="http://www.brz.gv.at/eproc/kdq/20180626">
  <item id="known-1" lastmod="2026-07-01T00:00:00"><url>http://kdq.test/r/known-1</url></item>
  <item id="new-1" lastmod="2026-07-02T00:00:00"><url>http://kdq.test/r/new-1</url></item>
  <item id="new-2" lastmod="2026-07-03T00:00:00"><url>http://kdq.test/r/new-2</url></item>
  <item id="new-3" lastmod="2026-07-04T00:00:00"><url>http://kdq.test/r/new-3</url></item>
</kdq>"""

SEKTOREN_RECORD = """<?xml version="1.0" encoding="UTF-16"?>
<KD_7_1_Z2 xmlns="http://www.brz.gv.at/eproc/kd/2018/12">
  <CONTRACTING_BODY><ADDRESS_CONTRACTING_BODY>
    <OFFICIALNAME>Stadtwerke Test GmbH</OFFICIALNAME>
  </ADDRESS_CONTRACTING_BODY></CONTRACTING_BODY>
  <OBJECT_CONTRACT>
    <TITLE><P>Lieferung von Schiebern</P></TITLE>
    <CPV_MAIN><CPV_CODE CODE="42131260"/></CPV_MAIN>
    <TYPE_CONTRACT CTYPE="SUPPLIES"/>
  </OBJECT_CONTRACT>
  <PROCEDURE><DATETIME_RECEIPT_TENDERS>2026-09-01T10:00:00</DATETIME_RECEIPT_TENDERS></PROCEDURE>
</KD_7_1_Z2>"""


class FakeKdqClient:
    """Serves catalog -> KDQ -> records; logs every requested URL."""

    def __init__(self):
        self.requested = []

    def get(self, url, **kw):
        self.requested.append(url)
        if "data.gv.at" in url:
            body = json.dumps({"result": {"results": [{"distributions": [
                {"access_url": ["http://kdq.test/kdq.xml"]}]}]}})
            return httpx.Response(200, text=body,
                                  request=httpx.Request("GET", url))
        if url.endswith("kdq.xml"):
            return httpx.Response(200, content=KDQ_XML.encode(),
                                  request=httpx.Request("GET", url))
        if url.endswith("new-1"):       # UTF-16 Sektoren record (WKO case)
            return httpx.Response(200,
                                  content=SEKTOREN_RECORD.encode("utf-16"),
                                  request=httpx.Request("GET", url))
        if url.endswith("new-2"):       # unknown root -> unparseable
            return httpx.Response(200, content=b"<WEIRD_ROOT/>",
                                  request=httpx.Request("GET", url))
        return httpx.Response(200, content=b"<KD_8_1_Z2/>",
                              request=httpx.Request("GET", url))


def test_kerndaten_fetch_skips_known_caps_loudly_and_parses_utf16(
        monkeypatch, caplog):
    monkeypatch.setattr(kerndaten.time, "sleep", lambda s: None)
    client = FakeKdqClient()
    with caplog.at_level("INFO"):
        records = kerndaten.fetch(
            known_ids={"kdq.test:known-1"}, client=client, per_kdq_cap=2)
    # the known item's record URL was never requested
    assert not any(u.endswith("known-1") for u in client.requested)
    # cap 2 of 3 new: new-3 postponed, loudly
    out = caplog.text
    assert "3 new items" in out and "fetching 2 this run" in out
    assert not any(u.endswith("new-3") for u in client.requested)
    # the UTF-16 Sektoren record parsed: KD_7_1_Z2 -> competition
    assert len(records) == 2
    assert records[0]["notice_type"] == "competition"
    assert records[0]["buyer_name"] == "Stadtwerke Test GmbH"
    assert records[0]["deadline"].tzinfo is not None
    # the unparseable one is REPORTED and STORED as a flagged row —
    # dropped, it could never enter known_ids: re-fetched forever,
    # consuming a cap slot every run
    assert "1/2 records unparseable" in out
    assert records[1]["source_notice_id"] == "kdq.test:new-2"
    assert records[1]["notice_type"] == "other"
    assert records[1]["title"] is None
    assert records[1]["raw_payload"] == "<WEIRD_ROOT/>"


# ------------------------------------------------------------- TED

def test_ted_fetch_paginates_and_backs_off(monkeypatch):
    monkeypatch.setattr(ted.time, "sleep", lambda s: None)
    state = {"calls": 0}

    def handler(request):
        state["calls"] += 1
        if state["calls"] == 1:
            return httpx.Response(429)
        page = json.loads(request.content)["page"]
        if page == 1:
            notices = [{"publication-number": f"n{i}"} for i in range(250)]
        else:
            notices = [{"publication-number": "last"}]
        return httpx.Response(200, json={
            "notices": notices, "totalNoticeCount": 251, "timedOut": False})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    records = ted.fetch(since=date(2026, 7, 1), client=client)
    assert len(records) == 251                # 429 retried, both pages read
    assert state["calls"] == 3


def test_ted_fetch_reports_timed_out_and_shortfall(monkeypatch, caplog):
    def handler(request):
        return httpx.Response(200, json={
            "notices": [{"publication-number": "n1"}],
            "totalNoticeCount": 63, "timedOut": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with caplog.at_level("WARNING"):
        records = ted.fetch(since=date(2026, 7, 1), client=client)
    out = caplog.text
    assert len(records) == 1
    assert "TIMED OUT" in out
    assert "1 of 63" in out                   # shortfall named, not silent


# ------------------------------------------------------ /tenders API

@pytest.mark.skipif(not DB, reason="no database reachable")
def test_tenders_endpoint_gates_and_serves(monkeypatch):
    from app.auth import SESSION_COOKIE, make_session_token
    from app.main import app

    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", "chef@example.com")
    client = TestClient(app)
    assert client.get("/tenders").status_code in (307, 401, 403)

    client.cookies.set(SESSION_COOKIE, make_session_token("chef@example.com"))
    response = client.get("/tenders", params={"relevant": "false",
                                              "limit": -5})
    assert response.status_code == 200        # negative limit clamped
    body = response.json()
    if body:
        assert {"source", "title", "relevance_reasons",
                "deadline"} <= set(body[0])


# ------------------------------------------------- Kerndaten -> eForms switch

EFORMS_FIXTURE = (__import__("pathlib").Path(__file__).parent / "fixtures"
                  / "tenders" / "eforms_sdk112_at.xml")


class SwitchedKdqClient(FakeKdqClient):
    """A Kerndatenquelle after 2026-10-01: same catalog, same listing
    format — but the records behind it are eForms (served UTF-16, the
    WKO case) next to a last legacy record."""

    def get(self, url, **kw):
        if url.endswith("new-2"):
            text = EFORMS_FIXTURE.read_bytes().decode("utf-8-sig")
            text = text.replace('encoding="UTF-8"', 'encoding="UTF-16"')
            self.requested.append(url)
            return httpx.Response(200, content=text.encode("utf-16"),
                                  request=httpx.Request("GET", url))
        return super().get(url, **kw)


def test_kdq_served_eforms_records_are_parsed_not_shelved(monkeypatch,
                                                          caplog):
    """BMJ-Rundschreiben 2026-0.151.233: from 2026-10-01 the metadata and
    Kerndatenquelle formats stay UNCHANGED, only the records become
    eForms. parse_record knows the legacy KD_* roots only, so every
    Austrian notice would have been stored as an unparseable 'other' —
    and, its id then known, never looked at again."""
    from app.tenders import safexml

    monkeypatch.setattr(kerndaten.time, "sleep", lambda s: None)
    with caplog.at_level("INFO"):
        records = kerndaten.fetch(known_ids={"kdq.test:known-1"},
                                  client=SwitchedKdqClient(), per_kdq_cap=2)

    assert [r["source"] for r in records] == ["kerndaten", "at_eforms"]
    eforms = records[1]
    assert eforms["source_notice_id"] == "kdq.test:new-2"   # the KDQ id
    assert eforms["notice_type"] == "competition"
    assert eforms["buyer_country"] == "AT"
    # the archive must re-parse: a utf-8 decode of the UTF-16 wire bytes
    # used to store replacement-character garbage the criteria and
    # document steps then failed on
    assert "\x00" not in eforms["raw_payload"]
    assert safexml.fromstring(eforms["raw_payload"].encode("utf-8")) \
        .tag.endswith("ContractNotice")
    assert "unparseable" not in caplog.text


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_kdq_served_eforms_ids_count_as_known(monkeypatch):
    """kerndaten.fetch stores KDQ-delivered eForms under source
    'at_eforms'. Left out of the known map, each such item would read as
    new on every run — re-fetched forever, eating the KDQ's cap."""
    import uuid as _uuid

    from app.models import TenderNotice
    from app.tenders import poll

    marker = f"kdq.test:switch-{_uuid.uuid4().hex[:8]}"
    session = SessionLocal()
    try:
        session.add(TenderNotice(
            source="at_eforms", source_notice_id=marker,
            notice_type="competition", title="t", buyer_name="b",
            buyer_country="AT", cpv_codes=[], relevance_score=0.0,
            relevance_reasons="test", relevant=False))
        session.commit()
        assert marker in poll._known_kerndaten()
    finally:
        session.query(TenderNotice).filter(
            TenderNotice.source_notice_id == marker).delete()
        session.commit()
        session.close()


def test_malformed_record_url_is_terminal_not_retried_forever(monkeypatch):
    """Measured live 2026-09-24: an AMA listing item whose <url> is
    literally 'EMPTY'. Treated as transient it was retried on every run
    and raised the 'source errors' alarm on every daily poll."""
    monkeypatch.setattr(kerndaten.time, "sleep", lambda s: None)

    class EmptyUrlClient(FakeKdqClient):
        def get(self, url, **kw):
            if url.endswith("kdq.xml"):
                self.requested.append(url)
                listing = KDQ_XML.replace(
                    "<url>http://kdq.test/r/new-1</url>", "<url>EMPTY</url>")
                return httpx.Response(200, content=listing.encode(),
                                      request=httpx.Request("GET", url))
            return super().get(url, **kw)

    client = EmptyUrlClient()
    failures: list = []
    records = kerndaten.fetch(known_ids={"kdq.test:known-1"}, client=client,
                              per_kdq_cap=1, failures=failures)
    assert failures == []                               # no daily alarm
    assert not any(u == "EMPTY" for u in client.requested)
    marker = next(r for r in records
                  if r["source_notice_id"] == "kdq.test:new-1")
    assert marker["notice_type"] == "other"             # enters known_ids

"""S7a: the AT eForms source (Kerndaten successor) — record parser
grounded in the REAL committed eForms fixture, fetch adapter with the
kerndaten operating rules (known-skip, cap, unparseable-stored,
failures sidecar), dormant-without-config."""

import json
import pathlib

import httpx

from app.tenders import at_eforms

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "tenders"


def test_parse_real_eforms_notice():
    payload = (FIXTURES / "eforms_sdk112_at.xml").read_bytes()
    record = at_eforms.parse_notice(payload, "at:test-1", "http://x/1")
    assert record is not None
    assert record["source"] == "at_eforms"
    assert record["notice_type"] == "competition"   # ContractNotice
    assert record["buyer_country"] == "AT"
    assert record["cpv_codes"]                       # real CPVs present
    assert all("-" not in c[:8] for c in record["cpv_codes"][:1])
    assert record["contract_nature"] == "supplies"
    assert record["title"]                           # BT-21, not an org
    assert record["publication_date"] is None or \
        record["publication_date"].tzinfo is not None
    if record["deadline"] is not None:
        assert record["deadline"].tzinfo is not None
    assert record["raw_suffix"] == "xml"


def test_parse_rejects_junk_and_unknown_roots():
    assert at_eforms.parse_notice(b"not xml", "at:x", "http://x") is None
    assert at_eforms.parse_notice(
        b"<Unrelated/>", "at:x", "http://x") is None


def test_deadline_combines_date_and_time_with_zone():
    parsed = at_eforms._parse_date_time("2026-08-06+02:00",
                                        "12:00:00+02:00")
    assert parsed is not None
    assert parsed.tzinfo is not None
    assert (parsed.year, parsed.hour) == (2026, 12)
    # naive components are Vienna local (the kerndaten rule)
    naive = at_eforms._parse_date_time("2026-08-06", None)
    assert naive.tzinfo is not None
    # wild-data guard
    assert at_eforms._parse_date_time("0001-01-01", None) is None


def test_listing_shapes_json_and_xml():
    entries = at_eforms._listing_urls(json.dumps([
        {"id": "n-1", "url": "http://x/n1.xml"},
        "http://x/n2.xml",
    ]).encode(), "http://x/index")
    assert ("n-1", "http://x/n1.xml") in entries
    assert ("n2.xml", "http://x/n2.xml") in entries
    ckan = at_eforms._listing_urls(json.dumps(
        {"results": [{"identifier": "a", "access_url":
                      ["http://x/a.xml"]}]}).encode(), "http://x")
    assert ckan == [("a", "http://x/a.xml")]
    xml = at_eforms._listing_urls(
        b"<urlset><url>http://x/s1.xml</url></urlset>", "http://x")
    assert xml == [("s1.xml", "http://x/s1.xml")]
    assert at_eforms._listing_urls(b"garbage", "http://x") == []


class FakeClient:
    def __init__(self, listing, records):
        self.listing = listing
        self.records = records
        self.requested = []

    def get(self, url, **kw):
        self.requested.append(url)
        request = httpx.Request("GET", url)
        if url.endswith("index.json"):
            return httpx.Response(200, content=self.listing,
                                  request=request)
        name = url.rsplit("/", 1)[-1]
        return httpx.Response(200, content=self.records[name],
                              request=request)


def test_fetch_skips_known_stores_unparseable_and_is_dormant(
        monkeypatch):
    monkeypatch.setattr(at_eforms.time, "sleep", lambda s: None)
    assert at_eforms.fetch(index_url="") == []      # dormant

    real = (FIXTURES / "eforms_sdk112_at.xml").read_bytes()
    listing = json.dumps([
        {"id": "known-1", "url": "http://x/known-1"},
        {"id": "new-1", "url": "http://x/new-1"},
        {"id": "weird-1", "url": "http://x/weird-1"},
    ]).encode()
    client = FakeClient(listing, {"new-1": real,
                                  "weird-1": b"<WeirdRoot/>"})
    failures: list = []
    records = at_eforms.fetch(
        known_ids={"at:known-1"}, client=client,
        index_url="http://x/index.json", failures=failures)
    assert not any(u.endswith("known-1") for u in client.requested)
    assert len(records) == 2
    by_id = {r["source_notice_id"]: r for r in records}
    assert by_id["at:new-1"]["notice_type"] == "competition"
    # the kerndaten lesson from day one: unparseable = stored 'other'
    assert by_id["at:weird-1"]["notice_type"] == "other"
    assert by_id["at:weird-1"]["raw_payload"]
    assert failures == []


def test_fetch_zero_listing_entries_is_loud(monkeypatch):
    monkeypatch.setattr(at_eforms.time, "sleep", lambda s: None)
    client = FakeClient(b"[]", {})
    failures: list = []
    records = at_eforms.fetch(known_ids=set(), client=client,
                              index_url="http://x/index.json",
                              failures=failures)
    assert records == []
    assert failures and "ZERO" in failures[0]


# ------------------------------------------ switch rehearsal (2026-09-24)
# Real Austrian eForms from TED (free reuse, contacts scrubbed), each the
# case that failed when served through a mock Kerndatenquelle.

def _real(pub):
    return (FIXTURES / f"eforms_ted_{pub}.xml").read_bytes()


def test_two_stage_notice_gets_its_participation_deadline():
    """neg-w-call publishes NO tender deadline — only BT-1311. Read alone,
    BT-131 left 9 of 17 real Austrian competitions (Wien Energie, Linz
    Service, Vorarlberger Energienetze) without the one date to act on."""
    record = at_eforms.parse_notice(_real("123005_2026"), "x", "u")
    assert record["deadline_kind"] == "teilnahme"
    assert record["deadline"].isoformat() == "2026-03-05T10:00:00+01:00"
    assert record["buyer_main_activity"] == "electricity"   # sector bonus
    assert record["framework"] is True                     # BT-765


def test_placeholder_contracting_party_is_skipped_never_stored():
    """A real ÖBB notice names its first contracting party '.'; the real
    buyer is the next one. If every party is a placeholder the buyer is
    unknown — never '.' and never a guessed side organization."""
    record = at_eforms.parse_notice(_real("633508_2025"), "x", "u")
    assert record["buyer_name"] == "ÖBB-Technische Services GmbH"

    only_placeholder = b"""<ContractNotice xmlns:cac="urn:c" xmlns:efac="urn:e">
      <cac:ContractingParty><cac:Party><cac:PartyIdentification>
        <ID>ORG-0001</ID></cac:PartyIdentification></cac:Party>
      </cac:ContractingParty>
      <efac:Organization><efac:Company><cac:PartyIdentification>
        <ID>ORG-0001</ID></cac:PartyIdentification>
        <cac:PartyName><Name>.</Name></cac:PartyName></efac:Company>
      </efac:Organization></ContractNotice>"""
    import xml.etree.ElementTree as ET
    assert at_eforms._buyer_name(ET.fromstring(only_placeholder)) is None


def test_contract_modification_is_a_change_not_a_result():
    """can-modif shares the award root; as 'result' it could fire a
    won/lost proposal on the original procedure."""
    record = at_eforms.parse_notice(_real("8128_2026"), "x", "u")
    assert record["notice_type"] == "change"


def test_publication_time_is_read_not_invented():
    """IssueTime was ignored and the deadline-style 23:59 filled in — on
    a Z-offset notice that rendered as the NEXT day in Vienna."""
    record = at_eforms.parse_notice(_real("123005_2026"), "x", "u")
    # IssueDate 2026-02-18+01:00 + IssueTime 15:26:43+01:00
    assert record["publication_date"].isoformat() == \
        "2026-02-18T15:26:43+01:00"


def test_placeholder_estimate_is_unknown():
    payload = (b'<PriorInformationNotice xmlns:cbc="urn:b"><cbc:ID>n</cbc:ID>'
               b'<cbc:EstimatedOverallContractAmount currencyID="EUR">0'
               b'</cbc:EstimatedOverallContractAmount>'
               b'</PriorInformationNotice>')
    record = at_eforms.parse_notice(payload, "x", "u")
    assert record["estimated_value"] is None and record["currency"] is None


def test_tool_placeholder_descriptions_are_not_quotes():
    """'{0}' as the Description of all 25 exclusion grounds: the
    Nachweis-Check showed '{0}' 25 times instead of the German labels."""
    from app.tenders.criteria import parse_eforms_criteria
    parsed = parse_eforms_criteria(_real("503203_2025"))
    grounds = [c for c in parsed["criteria"] if c["family"] == "ausschluss"]
    assert grounds
    assert all(c["verbatim_quote"] != "{0}" for c in grounds)
    assert all(c["description"] for c in grounds)          # labels kept


def test_structured_esignature_demand_becomes_a_criterion():
    """BT-744 has no Description, so it was dropped and the go/no-go QES
    check never saw a demand the notice states outright."""
    from app.tenders.criteria import parse_eforms_criteria
    parsed = parse_eforms_criteria(_real("123005_2026"))
    assert any(c["code"] == "esignature-submission" and
               "elektronische Signatur" in c["description"]
               for c in parsed["criteria"])


def test_ted_participation_deadline_is_read():
    from app.tenders import ted
    result = ted._deadline_and_kind(
        {"deadline-receipt-request": ["2026-03-05T10:00:00+01:00"]})
    assert result["deadline_kind"] == "teilnahme"
    assert result["deadline"].isoformat() == "2026-03-05T10:00:00+01:00"
    both = ted._deadline_and_kind({
        "deadline-receipt-request": ["2026-03-05T10:00:00+01:00"],
        "deadline-receipt-tender-date-lot": ["2026-04-01+02:00"],
        "deadline-receipt-tender-time-lot": ["12:00:00+02:00"]})
    assert both["deadline_kind"] == "teilnahme"            # earliest door


def test_breast_pump_compound_is_noise():
    from app.tenders.relevance import score_notice
    result = score_notice(
        title="Muttermilchabsaugpumpen und Abpumpsets",
        cpv_codes=["42122410"], contract_nature="supplies",
        buyer_main_activity="health")
    assert result.relevant is False


def test_legal_basis_is_kept_across_the_switch():
    """BT-01 was hard-coded None: Kerndaten carried USB/OSB and DÖE the
    CELEX code, so AT rows would lose their legal basis at the switch."""
    record = at_eforms.parse_notice(_real("123005_2026"), "x", "u")
    assert record["legal_basis"] == "32014L0025"          # sector directive

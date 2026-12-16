"""Source parsers against REAL payloads (TED reuse is free per Commission
Decision 2011/833/EU; Kerndaten fixtures CC BY 4.0, data.gv.at chain,
© respective contracting authorities). DÖE stays synthetic until its CC0
license note is re-confirmed on the live page."""

import io
import json
import pathlib
import zipfile
from datetime import date, timezone

from app.tenders import doee, kerndaten, ted

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "tenders"


# ------------------------------------------------------------------- TED

def _ted_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_ted_competition_record():
    record = ted.to_record(_ted_fixture("ted_competition.json"))
    assert record["source"] == "ted"
    assert record["source_notice_id"] == "511657-2025"
    assert record["notice_type"] == "competition"
    # German title preferred from the 24-language object
    assert record["title"].startswith("Deutschland")
    # buyer published under eng only -> language fallback, array unwrapped
    assert record["buyer_name"] == "Johanniter Unfall Hilfe e.V."
    assert record["buyer_country"] == "DE"          # DEU -> alpha-2
    assert "42122500" in record["cpv_codes"]
    assert len(record["cpv_codes"]) == len(set(record["cpv_codes"]))  # dedup
    assert record["contract_nature"] == "supplies"  # deduped array
    assert record["publication_date"].date() == date(2025, 8, 5)
    deadline = record["deadline"]
    assert (deadline.year, deadline.month, deadline.day) == (2026, 12, 31)
    assert deadline.hour == 11                      # date-lot + time-lot
    assert record["framework"] is False             # all lots "none"
    assert str(record["estimated_value"]) == "70500000"


def test_ted_result_record():
    record = ted.to_record(_ted_fixture("ted_result.json"))
    assert record["notice_type"] == "result"
    assert record["source_notice_id"]
    assert record["buyer_country"] in ("DE", "AT")


def test_ted_query_builder_speaks_alpha3_and_compact_dates():
    query = ted.build_query(date(2026, 7, 1), ["AT", "DE"],
                            ["4212", "4213", "4416"])
    assert "buyer-country IN (AUT DEU)" in query
    assert "classification-cpv IN (4212* 4213* 4416*)" in query
    assert "publication-date>=20260701" in query


# ------------------------------------------------------------- Kerndaten

def test_kerndaten_competition_record():
    xml = (FIXTURES / "kerndaten_competition.xml").read_text(encoding="utf-8")
    record = kerndaten.parse_record(xml, "evergabe.at:test-1", "http://x")
    assert record["notice_type"] == "competition"   # KD_8_1_Z2
    assert record["title"] == ("Multimodales IR- und Raman-"
                               "Spektroskopiesystem")   # <P> unwrapped
    assert record["buyer_name"].startswith("Paris Lodron Universität")
    assert record["cpv_codes"] == ["38510000", "38433000"]  # main + addl
    assert record["contract_nature"] == "supplies"  # CTYPE attr mapped
    deadline = record["deadline"]
    assert (deadline.year, deadline.month, deadline.day) == (2026, 8, 18)
    assert deadline.tzinfo is not None              # naive -> Vienna local
    assert record["publication_date"].date() == date(2026, 7, 28)
    assert record["buyer_country"] == "AT"


def test_kerndaten_award_record():
    xml = (FIXTURES / "kerndaten_award.xml").read_text(encoding="utf-8")
    record = kerndaten.parse_record(xml, "sv:202604", "http://x")
    assert record["notice_type"] == "result"        # KD_8_2_Z1
    assert record["legal_basis"] in ("OSB", "USB", None)
    assert record["deadline"] is None               # awards have none


def test_kerndaten_unknown_root_is_skipped():
    assert kerndaten.parse_record("<foo/>", "x:1", "http://x") is None
    assert kerndaten.parse_record("not xml", "x:1", "http://x") is None


def test_wild_dates_become_none_never_a_crash():
    """Live find: real Kerndaten records carry year-1 dates PostgreSQL
    rejects — implausible years mean 'no date' in every parser."""
    assert kerndaten._parse_dt("0001-01-01T00:00:00") is None
    assert kerndaten._parse_dt("9999-12-31") is None
    assert kerndaten._parse_dt("2026-08-18T10:00:00") is not None
    assert ted._parse_ted_date("0001-01-01Z") is None


def test_kdq_listing_yields_host_prefixed_ids():
    class FakeResponse:
        content = (FIXTURES / "kdq_listing.xml").read_bytes()

        def raise_for_status(self):
            pass

    class FakeClient:
        def get(self, url, **kw):
            return FakeResponse()

    items = kerndaten.kdq_items(
        FakeClient(), "https://opendata.sozialversicherung.at/BVergG/kdq.xml")
    assert items
    item_id, lastmod, url = items[0]
    assert item_id.startswith("opendata.sozialversicherung.at:")
    assert url.startswith("http")
    # lastmod is the amendment marker — records are modified IN PLACE
    # under the same id; dropping it made every amendment invisible
    assert lastmod and kerndaten._parse_dt(lastmod) is not None


# ------------------------------------------------------------------ DÖE

def _doee_zip(buyer_role="buyer"):
    """Synthetic one-notice day mirroring the probed table shapes."""
    def csv_bytes(header, *rows):
        return ("\n".join([header, *rows]) + "\n").encode("utf-8")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notice.csv", csv_bytes(
            "noticeIdentifier,noticeVersion,procedureIdentifier,"
            "procedureLegalBasis,formType,noticeType,publicationDate",
            "aaa-1,01,proc-9,de-uvgo,competition,cn-standard,"
            "2026-07-28T22:00:00Z"))
        archive.writestr("purpose.csv", csv_bytes(
            "noticeIdentifier,noticeVersion,lotIdentifier,"
            "internalIdentifier,mainNature,additionalNature,title,"
            "estimatedValue,estimatedValueCurrency,description",
            # notice-level mainNature BLANK — live-data reality; the
            # unique lot-level value must carry
            "aaa-1,01,,,,,Lieferung von Absperrschiebern DN100,,,x",
            "aaa-1,01,LOT-0001,,supplies,,Los 1,,,x"))
        archive.writestr("organisation.csv", csv_bytes(
            "noticeIdentifier,noticeVersion,organisationName,"
            "organisationIdentifier,organisationCity,organisationPostCode,"
            "organisationCountrySubdivision,organisationCountryCode,"
            "organisationInternetAddress,organisationNaturalPerson,"
            "organisationRole,buyerProfileURL,buyerLegalType,"
            "buyerContractingEntity,winnerSize,winnerOwnerNationality,"
            "winnerListed",
            f"aaa-1,01,Stadtwerke Musterstadt,,,,,DE,,,{buyer_role},,,,,,",
            "aaa-1,01,Prüfstelle,,,,,DE,,,reviewer,,,,,,"))
        archive.writestr("classification.csv", csv_bytes(
            "noticeIdentifier,noticeVersion,lotIdentifier,"
            "classificationType,mainClassificationCode,"
            "additionalClassificationCodes,options",
            # comma-packed additional codes = the LIVE dialect (the format
            # doc suggested spaces; real exports use commas)
            '"aaa-1",01,,cpv,42131260,"42130000,44163000",'))
    return buffer.getvalue()


def test_doee_export_parsing():
    records = doee.parse_export(_doee_zip(), date(2026, 7, 29))
    assert len(records) == 1
    record = records[0]
    assert record["source_notice_id"] == "aaa-1-01"  # id + exact version
    assert record["title"] == "Lieferung von Absperrschiebern DN100"
    assert record["buyer_name"] == "Stadtwerke Musterstadt"
    assert record["cpv_codes"] == ["42131260", "42130000", "44163000"]
    assert record["contract_nature"] == "supplies"
    assert record["legal_basis"] == "de-uvgo"        # below-threshold marker
    assert record["deadline"] is None                # BT-131 absent from CSV
    assert record["publication_date"].tzinfo == timezone.utc


def test_doee_notice_without_buyer_row_stays_none():
    """Measured: 8/1207 notices lack an organisationRole=='buyer' row —
    the buyer stays None, never borrowed from another role."""
    records = doee.parse_export(_doee_zip(buyer_role="serv-prov"),
                                date(2026, 7, 29))
    assert records[0]["buyer_name"] is None


def test_kerndaten_record_fetch_failures_are_visible_and_terminal_404_marked(
        monkeypatch):
    """A failing record URL was only printed: poll() reported success, the
    id never entered known_ids, and the record re-consumed a cap slot
    (plus the politeness sleep) on EVERY future run — a dead url at the
    head of a listing permanently starved the items behind it."""
    import httpx as _httpx

    kdq_listing = (FIXTURES / "kdq_listing.xml").read_bytes()

    class FakeResponse:
        def __init__(self, content=b"", status=200, url="http://x"):
            self.content = content
            self.status_code = status
            self._url = url

        def raise_for_status(self):
            if self.status_code >= 400:
                raise _httpx.HTTPStatusError(
                    f"{self.status_code}", request=_httpx.Request(
                        "GET", self._url), response=self)

    class FakeClient:
        def __init__(self, record_status):
            self.record_status = record_status

        def get(self, url, **kw):
            if url.endswith("kdq.xml") or "kdq" in url.lower():
                return FakeResponse(kdq_listing)
            return FakeResponse(b"", status=self.record_status, url=url)

        def close(self):
            pass

    monkeypatch.setattr(kerndaten, "discover_kdqs",
                        lambda client: [("https://x/kdq.xml", kdq_listing)])
    monkeypatch.setattr(kerndaten.time, "sleep", lambda s: None)

    # transient 503: loud in failures, NOT stored (retried next run)
    failures = []
    records = kerndaten.fetch(set(), client=FakeClient(503),
                              per_kdq_cap=3, failures=failures)
    assert records == []
    assert failures and "fetch" in failures[0]

    # terminal 404: stored as a flagged marker so the id enters known_ids
    failures = []
    records = kerndaten.fetch(set(), client=FakeClient(404),
                              per_kdq_cap=3, failures=failures)
    assert records and all(r["notice_type"] == "other" for r in records)
    assert all("HTTP 404" in r["raw_payload"] for r in records)
    assert not failures  # nothing transient left to escalate


def test_ted_deadline_keeps_the_clock_when_arrays_are_misaligned():
    """TED omits the time for some lots. A length mismatch used to drop
    the clock for EVERY lot, collapsing a 10:00 deadline to 00:00 —
    with the earliest-lot convention that reports 'Frist abgelaufen' a
    day early and no-goes a tender still open that morning."""
    aligned = ted._deadline({
        "deadline-receipt-tender-date-lot": ["2026-10-01Z", "2026-10-05Z"],
        "deadline-receipt-tender-time-lot": ["10:00:00Z", "12:00:00Z"]})
    assert (aligned.hour, aligned.day) == (10, 1)      # earliest lot

    # misaligned but unanimous: the single published time is unambiguous
    recovered = ted._deadline({
        "deadline-receipt-tender-date-lot": ["2026-10-01Z", "2026-10-05Z",
                                             "2026-10-09Z"],
        "deadline-receipt-tender-time-lot": ["10:00:00Z", "10:00:00Z"]})
    assert (recovered.hour, recovered.day) == (10, 1)

    # misaligned AND contradictory: the date stands alone, never an
    # invented hour
    bare = ted._deadline({
        "deadline-receipt-tender-date-lot": ["2026-10-01Z", "2026-10-05Z",
                                             "2026-10-09Z"],
        "deadline-receipt-tender-time-lot": ["10:00:00Z", "16:00:00Z"]})
    assert (bare.hour, bare.day) == (0, 1)

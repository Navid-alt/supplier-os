"""Tender ingest guards that only a real database proves: idempotency on
the (source, notice-id) unique key, the cross-source duplicate FLAG
(never suppression), and creation-time relevance persistence."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from app.db import SessionLocal, engine
from app.models import TenderNotice
from app.tenders.store import ingest

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")


@pytest.fixture()
def session(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    s = SessionLocal()
    yield s
    s.rollback()
    s.query(TenderNotice).filter(
        TenderNotice.source_notice_id.like("t1test-%")).delete(
        synchronize_session=False)
    s.commit()
    s.close()


def _record(**overrides):
    base = {
        "source": "ted",
        "source_notice_id": "t1test-001",
        "procedure_id": "t1test-proc-1",
        "notice_type": "competition",
        "title": "Rahmenvereinbarung Absperrschieber DN100",
        "buyer_name": "Berliner Wasserbetriebe",
        "buyer_country": "DE",
        "buyer_main_activity": "water",
        "cpv_codes": ["42131260"],
        "contract_nature": "supplies",
        "publication_date": datetime(2026, 7, 30, tzinfo=timezone.utc),
        "deadline": datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc),
        "framework": True,
        "raw_payload": '{"probe": true}',
        "raw_suffix": "json",
    }
    base.update(overrides)
    return base


def test_ingest_scores_archives_and_is_idempotent(session):
    notice, created = ingest(session, _record())
    assert created
    assert notice.relevant and notice.relevance_score >= 0.8
    assert "Lieferleistung ✓" in notice.relevance_reasons
    assert notice.raw_ref and notice.raw_ref.endswith(".json")

    again, created_again = ingest(session, _record())
    assert not created_again
    assert again.id == notice.id
    count = session.query(TenderNotice).filter_by(
        source_notice_id="t1test-001").count()
    assert count == 1


def test_cross_source_duplicate_flagged_never_suppressed(session):
    ted_row, _ = ingest(session, _record())
    doee_row, created = ingest(session, _record(
        source="doee", source_notice_id="t1test-002"))
    assert created                                  # both rows exist
    assert doee_row.cross_source_duplicate_of == ted_row.id
    # a different notice type of the same procedure is NOT a twin
    result_row, _ = ingest(session, _record(
        source="doee", source_notice_id="t1test-003",
        notice_type="result"))
    assert result_row.cross_source_duplicate_of is None


def test_irrelevant_notice_is_stored_with_its_reasons(session):
    notice, created = ingest(session, _record(
        source_notice_id="t1test-004", procedure_id=None,
        title="Beschaffung eines Löschfahrzeugs",
        buyer_name="Feuerwehr Musterstadt", buyer_main_activity=None,
        cpv_codes=["42122110"]))
    assert created
    assert not notice.relevant                      # flagged...
    assert "Störbegriff" in notice.relevance_reasons
    assert notice.id is not None                    # ...but stored


def test_raw_archive_is_byte_verbatim_and_identity_survives_crlf(tmp_path,
                                                                 monkeypatch):
    """The archive is the re-parse source of truth and the amendment
    identity check. Default text-mode writing doubled the carriage
    returns of a CRLF payload (what most HTTP sources serve): the file
    was corrupted AND never compared equal again, so every re-poll of an
    amended notice looked like a fresh amendment and spent the cap."""
    from app import rawstore
    from app.tenders.store import _archive, _same_payload

    monkeypatch.setattr(rawstore, "root", lambda: tmp_path)
    crlf = "<a>\r\n  <b/>\r\n</a>\r\n"
    ref = _archive({"source": "ted", "raw_payload": crlf, "raw_suffix": "xml"})
    path = rawstore.resolve(ref)

    assert path.read_bytes() == crlf.encode("utf-8")      # verbatim
    assert _same_payload(path.read_text(encoding="utf-8"), crlf)
    # a genuinely different payload is still different
    assert not _same_payload(path.read_text(encoding="utf-8"),
                             "<a>\r\n  <c/>\r\n</a>\r\n")

"""T3 LV ingestion: GAEB XML parsing against the OFFICIAL 83Z sample
(published by GAEB for implementers) and a synthetic supply LV, the
deterministic spec harvest on shared dictionaries, format detection, and
the DB-backed ingest with matching against a catalog batch."""

import pathlib
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.tenders.lv import detect_format, harvest, parse_gaeb_xml

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "tenders"

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False


# ------------------------------------------------------------- parsing

def test_official_gaeb_sample_parses_completely():
    payload = (FIXTURES / "gaeb_x83z_official.xml").read_bytes()
    positions = parse_gaeb_xml(payload)
    assert len(positions) == 11                 # every Item found
    first = positions[0]
    assert first["rn"] == "10.0010"             # category + item RNoParts
    assert first["unit"] == "m2"
    assert first["quantity"] is None            # Z variant carries no Qty
    assert first["short_text"].startswith("Sauberkeitsschicht Beton")
    assert "gesondert" in first["long_text"]


def test_valve_lv_parses_with_quantities():
    payload = (FIXTURES / "gaeb_x83_valves.xml").read_bytes()
    positions = parse_gaeb_xml(payload)
    assert len(positions) == 3
    assert positions[0]["rn"] == "01.0010"
    assert positions[0]["quantity"] == Decimal("40")
    assert positions[0]["unit"] == "St"
    assert positions[0]["short_text"] == \
        "Absperrschieber DN100 PN16 weichdichtend"


def test_format_detection():
    xml = (FIXTURES / "gaeb_x83z_official.xml").read_bytes()
    assert detect_format(xml, "a.x83") == "gaeb-xml"
    assert detect_format(b"00ABC\r\n11XYZ\r\n", "lv.d83") == "gaeb90"
    assert detect_format(b"PK\x03\x04zipbytes", "a.zip") is None


# ------------------------------------------------------------- harvest

def test_harvest_valve_position():
    result = harvest(
        "Absperrschieber DN100 PN16 weichdichtend",
        "Absperrschieber nach EN 1074-1/-2, weichdichtend, Gehäuse aus "
        "Sphäroguss EN-JS1030, mit Flanschen nach EN 1092-2.")
    assert result["family"] == "absperrschieber"
    assert result["specs"]["dn"] == 100
    assert result["specs"]["pn"] == 16
    assert result["specs"]["werkstoff"] == "GGG40"   # EN-JS1030
    assert result["specs"]["anschluss"] == "flansch"
    assert "DN 100 ✓ (Kurztext)" in result["reasons"]
    assert "Werkstoff GGG40 ✓ (Langtext)" in result["reasons"]


def test_harvest_short_text_outranks_long_text():
    """'wie vor, jedoch DN 80' style: the position's own words win."""
    result = harvest("Schieber wie vor, jedoch DN 80",
                     "Grundposition DN 100 siehe Pos. 0010")
    assert result["specs"]["dn"] == 80


def test_harvest_preserves_ambiguity_never_guesses():
    result = harvest("Absperrklappe DN200, Scheibe Edelstahl", None)
    assert result["specs"]["werkstoff"] == ["1.4301", "1.4307",
                                            "1.4404", "1.4408"]
    assert "Kandidaten" in result["reasons"]
    result = harvest("Verlegung Rohrleitung PN10 PN16", None)
    assert "pn" not in result["specs"]            # two distinct PN: flagged
    assert "PN mehrdeutig" in result["reasons"]


def test_harvest_dual_pn_and_unknown_family():
    result = harvest("Schieber PN 10/16 DN150", None)
    assert result["specs"]["pn"] == [10, 16]
    assert result["family"] == "absperrschieber"  # LV extra term
    result = harvest("Schachtabdeckung Klasse D400", None)
    assert result["family"] is None
    assert "Familie unbekannt" in result["reasons"]


def test_harvest_dn_range_is_flagged_never_the_survivor():
    """'DN100-DN65' (reducers, series spans): the lookahead kills only
    the first endpoint — the survivor must not become a confident DN."""
    for sample in ("Flanschanschluss DN100-DN65",
                   "Absperrventile DN50 - DN32 inkl. Dämmung",
                   "Übergangsstück DN80/DN65"):
        result = harvest(sample, None)
        assert "dn" not in result["specs"], sample
        assert "DN-Bereich" in result["reasons"], sample


def test_harvest_dual_pn_with_conflicting_extra_pn_is_flagged():
    result = harvest("Schieber PN 10/16, Anschluss PN25", None)
    assert "pn" not in result["specs"]
    assert "PN mehrdeutig" in result["reasons"]


def test_harvest_gehaeuse_clause_beats_trim_werkstoffnummer():
    """'Gehäuse aus Sphäroguss ..., Scheibe 1.4408': the embedded trim
    number must not become the body material."""
    result = harvest(
        "Absperrklappe DN200 PN10",
        "Gehäuse aus Sphäroguss EN-GJS-400-15, Scheibe 1.4408, "
        "Antrieb Handhebel.")
    assert result["specs"]["werkstoff"] == "GGG40"


def test_harvest_accessory_head_blocks_family():
    result = harvest("Einbaugarnitur für Absperrschieber DN100", None)
    assert result["family"] is None
    result = harvest("Absperrklappen Flanschanschluss DN100 "
                     "inkl. Dämmung", None)
    assert result["family"] == "absperrklappe"    # accessory word AFTER


# ------------------------------------------------------- ingest + match

@pytest.mark.skipif(not DB, reason="no database reachable")
def test_ingest_lv_end_to_end(tmp_path, monkeypatch):
    from app.config import settings
    from app.models import (
        CatalogImportBatch,
        CatalogProduct,
        TenderDocument,
        TenderPosition,
    )
    from app.tenders.lv import ingest_lv
    from app.tenders.store import ingest

    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    session = SessionLocal()
    try:
        notice, _ = ingest(session, {
            "source": "ted", "source_notice_id": "t3test-lv-1",
            "notice_type": "competition",
            "title": "Lieferung Absperrschieber", "buyer_name": "SW Test",
            "cpv_codes": ["42131260"], "contract_nature": "supplies",
            "raw_payload": "{}",
        })
        batch = CatalogImportBatch(source_filename="t3test-batch",
                                   row_count=1, active=False,
                                   notes="LV test")
        session.add(batch)
        session.flush()
        session.add(CatalogProduct(
            import_batch_id=batch.id, article_no="AS-100-16",
            name="Absperrschieber DN100 PN16 GGG40",
            product_family="absperrschieber",
            attributes={"dn": 100, "pn": 16, "werkstoff": "GGG40",
                        "anschluss": "flansch"}))
        document = TenderDocument(notice_id=notice.id, kind="file",
                                  filename="lv.x83", fmt="gaeb-xml")
        session.add(document)
        session.flush()

        payload = (FIXTURES / "gaeb_x83_valves.xml").read_bytes()
        stats = ingest_lv(session, document, payload, batch=batch)
        assert stats["positions"] == 3
        assert stats["with_family"] == 2          # hydrant has none
        assert stats["auto"] == 1                 # the DN100 Schieber
        rows = session.query(TenderPosition).filter_by(
            document_id=document.id).order_by(TenderPosition.rn).all()
        first = rows[0]
        assert first.match and first.match[0]["chosen"]
        assert "dn=100 ✓" in first.match[0]["reasoning"]
        assert first.match_batch_id == batch.id   # pinning transparency
        # idempotent per document
        again = ingest_lv(session, document, payload, batch=batch)
        assert "skipped" in again
    finally:
        session.rollback()
        session.execute(text(
            "delete from tender_position where notice_id in (select id "
            "from tender_notice where source_notice_id like 't3test-%')"))
        session.execute(text(
            "delete from tender_document where notice_id in (select id "
            "from tender_notice where source_notice_id like 't3test-%')"))
        session.execute(text(
            "delete from tender_notice "
            "where source_notice_id like 't3test-%'"))
        session.execute(text(
            "delete from catalog_product where import_batch_id in (select "
            "id from catalog_import_batch where source_filename "
            "= 't3test-batch')"))
        session.execute(text(
            "delete from catalog_import_batch "
            "where source_filename = 't3test-batch'"))
        session.commit()
        session.close()

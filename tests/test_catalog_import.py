"""Generic ERP catalog import (CSV/XLSX + JSON column mapping): German
numbers, Decimal money, price units, the shared enrichment scans with the
structured columns as the higher tier, conflicts flagged never guessed,
accessory-guard parity with DATANORM, inactive-by-default batches, and
the re-import rule that an inactive trial never retires the live batch.
Pure tests plus DB-backed run() tests (auto-skip without a database)."""

import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import text

from scripts.import_catalog import (
    MappingError,
    build_articles,
    enrich_row,
    is_accessory_name,
    load_mapping,
    parse_number,
    read_table,
    run,
)

try:
    from app.db import engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

COLUMNS = {"article_no": "Artikelnummer", "name": "Bezeichnung",
           "list_price": "Listenpreis", "cost_price": "EK", "unit": "ME",
           "price_unit": "PE", "rabattgruppe": "RG", "family": "WG",
           "dn": "DN", "pn": "PN", "werkstoff": "Werkstoff",
           "anschluss": "Anschluss", "description": "Langtext"}
HEADER = ("Artikelnummer;Bezeichnung;Listenpreis;EK;ME;PE;RG;WG;DN;PN;"
          "Werkstoff;Anschluss;Langtext")


def write_mapping(tmp_path, **extra):
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps({"columns": COLUMNS, **extra}),
                    encoding="utf-8")
    return path


def write_csv(tmp_path, lines, encoding="utf-8", name="artikel.csv"):
    path = tmp_path / name
    path.write_bytes(("\r\n".join([HEADER, *lines]) + "\r\n")
                     .encode(encoding))
    return path


def article(**kw):
    base = {"article_no": "A1", "name": "", "description": None,
            "family": "", "dn": "", "pn": "", "werkstoff": "",
            "anschluss": ""}
    return {**base, **kw}


# ------------------------------------------------------------- parsing

def test_german_number_notation():
    assert parse_number("1.234,56") == Decimal("1234.56")
    assert parse_number("12,5") == Decimal("12.5")
    assert parse_number("1 234,00 €") == Decimal("1234.00")
    assert parse_number("1,234.56", decimal=".") == Decimal("1234.56")
    assert parse_number(55.21) == Decimal("55.21")       # native XLSX number
    assert parse_number("") is None and parse_number(None) is None
    with pytest.raises(ValueError):
        parse_number("auf Anfrage")


def test_mapping_validation(tmp_path):
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"columns": {"article_no": "A",
                                            "listprice": "P"}}),
                    encoding="utf-8")
    with pytest.raises(MappingError, match="listprice"):
        load_mapping(path)                      # typo dies loudly
    path.write_text(json.dumps({"columns": {"article_no": "A"}}),
                    encoding="utf-8")
    with pytest.raises(MappingError, match="name"):
        load_mapping(path)


def test_missing_file_column_is_a_mapping_error(tmp_path):
    mapping = load_mapping(write_mapping(tmp_path))
    path = tmp_path / "x.csv"
    path.write_text("Artikelnummer;Bezeichnung\r\nA1;Klappe\r\n",
                    encoding="utf-8")
    with pytest.raises(MappingError, match="Listenpreis"):
        read_table(path, mapping)


def test_rows_prices_units_and_honest_gaps(tmp_path):
    mapping = load_mapping(write_mapping(tmp_path))
    path = write_csv(tmp_path, [
        "AK-1;Absperrklappe DN100 PN16 GGG40;1.234,50;700,00;Stk;1;AKG;;;;;;",
        "SCH-1;Schraube M12;5,52;;Stk;100;S1;;;;;;",
        "X-1;Kugelhahn DN25;auf Anfrage;;Stk;1;KH;;;;;;",
        "X-2;Kugelhahn DN32;12,00;;Stk;7;KH;;;;;;",       # unknown PE
        ";Ohne Nummer;1,00;;Stk;1;;;;;;;",
        "Z-1;Nullpreis;0,00;;Stk;1;;;;;;;",
    ])
    articles, report = build_articles(read_table(path, mapping), mapping)
    by_no = {a["article_no"]: a for a in articles}
    assert by_no["AK-1"]["list_price"] == Decimal("1234.50")
    assert by_no["AK-1"]["cost_price"] == Decimal("700.00")
    assert by_no["AK-1"]["rabattgruppe"] == "AKG"
    assert by_no["SCH-1"]["list_price"] == Decimal("0.06")   # per 100
    assert by_no["X-1"]["list_price"] is None                 # never guessed
    assert by_no["X-2"]["list_price"] is None                 # unknown PE
    assert by_no["Z-1"]["list_price"] is None                 # 0.00 != price
    assert report["skipped_incomplete"] == 1
    assert report["unknown_price_unit"] == 1
    assert report["bad_price"] == 2
    assert report["unpriced"] == 3


def test_conflicting_duplicates_are_skipped_identical_ones_merged(tmp_path):
    mapping = load_mapping(write_mapping(tmp_path))
    path = write_csv(tmp_path, [
        "D-1;Klappe;10,00;;Stk;1;;;;;;;",
        "D-1;Klappe;12,00;;Stk;1;;;;;;;",       # which price? unknowable
        "S-1;Klappe;10,00;;Stk;1;;;;;;;",
        "S-1;Klappe;10,00;;Stk;1;;;;;;;",       # harmless repeat
    ])
    articles, report = build_articles(read_table(path, mapping), mapping)
    assert [a["article_no"] for a in articles] == ["S-1"]
    assert report["duplicates_skipped"] == ["D-1"]
    assert report["duplicates_merged"] == 1


def test_cp1252_export_is_read_by_auto_encoding(tmp_path):
    mapping = load_mapping(write_mapping(tmp_path))
    path = write_csv(tmp_path, ["R-1;Rückschlagventil DN50;99,00;;Stk;1;;;;;;;"],
                     encoding="cp1252")
    (row,) = read_table(path, mapping)
    assert row["Bezeichnung"] == "Rückschlagventil DN50"


def test_xlsx_export(tmp_path):
    import openpyxl
    book = openpyxl.Workbook()
    book.active.append(HEADER.split(";"))
    book.active.append([4711, "Absperrklappe DN80 PN16", 245.9, 150, "Stk",
                        1, "AKG", None, None, None, None, None, None])
    path = tmp_path / "artikel.xlsx"
    book.save(path)
    mapping = load_mapping(write_mapping(tmp_path))
    (a,), _ = build_articles(read_table(path, mapping), mapping)
    assert a["article_no"] == "4711"             # not '4711.0'
    assert a["list_price"] == Decimal("245.90")
    assert a["cost_price"] == Decimal("150.00")


# --------------------------------------------------------- enrichment

def test_name_enrichment_uses_the_shared_scans():
    extra = enrich_row(article(name="Absperrklappe Zwischenflansch DN100 "
                                    "PN16 GGG40"))
    assert extra["family"] == "absperrklappe"
    assert extra["attributes"] == {"dn": 100, "pn": 16, "werkstoff": "GGG40",
                                   "anschluss": "wafer"}


def test_structured_columns_fill_what_the_name_lacks():
    extra = enrich_row(article(name="Klappe Typ 57", family="Absperrklappen",
                               dn="DN 150", pn="16", werkstoff="1.4408",
                               anschluss="Zwischenflansch"))
    assert extra["family"] == "absperrklappe"
    assert extra["attributes"] == {"dn": 150, "pn": 16,
                                   "werkstoff": "1.4408",
                                   "anschluss": "wafer"}


def test_column_vs_name_conflict_writes_no_attribute():
    extra = enrich_row(article(name="Absperrklappe DN80 PN16 GGG40",
                               dn="100", werkstoff="1.4408"))
    assert "dn" not in extra["attributes"]
    assert "werkstoff" not in extra["attributes"]
    assert extra["attributes"]["pn"] == 16
    assert extra["conflicts"] == 2
    assert "DN-Konflikt: Spalte DN100, Bezeichnung DN80" in extra["description"]
    assert "Werkstoff-Konflikt: Spalte 1.4408, Bezeichnung GGG40" \
        in extra["description"]


def test_dual_pn_column_is_a_list_and_ambiguous_columns_are_noted():
    extra = enrich_row(article(name="Absperrschieber", pn="PN 10/16",
                               anschluss="Gewinde", werkstoff="Edelstahl"))
    assert extra["attributes"]["pn"] == [10, 16]
    assert "anschluss" not in extra["attributes"]
    assert "werkstoff" not in extra["attributes"]
    assert "Anschluss-Spalte nicht eindeutig: Gewinde" in extra["description"]


def test_accessory_never_takes_a_valve_family_even_from_the_column():
    """ERP product groups file spares under their valve: 'Dichtungssatz'
    in Warengruppe 'Absperrklappen' must not become an Absperrklappe the
    matcher can auto-choose."""
    for name in ("Dichtungssatz für Absperrklappe DN100",
                 "Handhebel DN100"):
        assert is_accessory_name(name), name
        extra = enrich_row(article(name=name, family="absperrklappe"))
        assert extra["family"] is None, name
    assert not is_accessory_name("Absperrklappe mit Antrieb DN80 PN16")
    assert enrich_row(article(name="Absperrklappe mit Antrieb DN80",
                              family="absperrklappe"))["family"] \
        == "absperrklappe"


def test_family_column_map_and_conflict():
    values = {"AK": "absperrklappe"}
    assert enrich_row(article(name="Typ 57 DN80", family="ak"),
                      values)["family"] == "absperrklappe"
    clash = enrich_row(article(name="Kugelhahn DN25", family="AK"), values)
    assert clash["family"] is None and clash["conflicts"] == 1
    unknown = enrich_row(article(name="Typ 57", family="Sonstiges"))
    assert unknown["family"] is None
    assert "Familie nicht zuordenbar: Sonstiges" in unknown["description"]


def test_ari_product_line_map_is_not_applied_to_generic_names():
    """The DATANORM importer's last family tier maps ARI line names
    ('safe' -> Sicherheitsventil); on a generic ERP export that is a
    guess, not evidence."""
    assert enrich_row(article(name="Safety-Kupplung DN50"))["family"] is None
    assert enrich_row(article(name="Rückschlagventil Check DN50"))[
        "family"] == "rueckschlagventil"            # keyword evidence stays


def test_dn_column_against_a_name_range_is_a_conflict():
    extra = enrich_row(article(name="Stutzen DN200-400", dn="300"))
    assert "dn" not in extra["attributes"]


# ------------------------------------------------------------ DB-backed

@pytest.mark.skipif(not DB, reason="no database reachable")
def test_run_creates_inactive_batch_with_commercial_columns(tmp_path):
    from app.db import SessionLocal
    from app.models import CatalogImportBatch, CatalogProduct
    tag = uuid.uuid4().hex[:6].upper()
    mapping = write_mapping(tmp_path, source_label="Test-ERP")
    path = write_csv(tmp_path, [
        f"T{tag}-1;Absperrklappe DN100 PN16 GGG40;1.234,50;700,00;Stk;1;"
        "AKG;;;;;;",
        f"T{tag}-2;Kugelhahn DN25 PN40;55,00;;PCE;1;KHE;;;;;;",
        f"T{tag}-2;Kugelhahn DN25 PN40;56,00;;PCE;1;KHE;;;;;;",
    ], name=f"erp_{tag}.csv")
    batch_id = run(path, mapping)
    session = SessionLocal()
    try:
        batch = session.get(CatalogImportBatch, batch_id)
        assert batch.active is False                     # never auto-live
        assert batch.source_filename == f"KATALOG erp_{tag}.csv"
        assert "Test-ERP" in batch.notes
        assert "WARNUNG: 1 Artikelnummer(n)" in batch.notes
        (product,) = session.query(CatalogProduct).filter_by(
            import_batch_id=batch.id).all()
        assert product.rabattgruppe == "AKG" and product.unit == "Stk"
        assert product.list_price == Decimal("1234.50")
        assert product.cost_price == Decimal("700.00")
        assert product.product_family == "absperrklappe"
        assert product.attributes["dn"] == 100
    finally:
        session.query(CatalogProduct).filter_by(
            import_batch_id=batch_id).delete()
        session.query(CatalogImportBatch).filter_by(id=batch_id).delete()
        session.commit()
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_dry_run_writes_nothing(tmp_path):
    from app.db import SessionLocal
    from app.models import CatalogImportBatch
    tag = uuid.uuid4().hex[:6]
    path = write_csv(tmp_path, ["A-1;Klappe;1,00;;Stk;1;;;;;;;"],
                     name=f"dry_{tag}.csv")
    assert run(path, write_mapping(tmp_path), dry_run=True) is None
    session = SessionLocal()
    try:
        assert session.query(CatalogImportBatch).filter_by(
            source_filename=f"KATALOG dry_{tag}.csv").count() == 0
    finally:
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_inactive_reimport_never_retires_the_live_batch(tmp_path):
    """An inactive trial re-import of the live file used to delete or
    switch off the live batch — matching was left with no catalog. Pinned
    for the generic importer AND the DATANORM one."""
    from app.db import SessionLocal
    from app.models import CatalogImportBatch, CatalogProduct
    tag = uuid.uuid4().hex[:6]
    mapping = write_mapping(tmp_path)
    path = write_csv(tmp_path, [f"L{tag};Klappe;1,00;;Stk;1;;;;;;;"],
                     name=f"live_{tag}.csv")
    live = run(path, mapping, activate=True)
    trial = run(path, mapping)
    session = SessionLocal()
    try:
        assert session.get(CatalogImportBatch, live).active is True
        assert session.get(CatalogImportBatch, trial).active is False
        # an ACTIVATED re-import replaces the unreferenced old batches
        newest = run(path, mapping, activate=True)
        session.expire_all()
        assert session.get(CatalogImportBatch, live) is None
        assert session.get(CatalogImportBatch, trial) is None
        assert session.get(CatalogImportBatch, newest).active is True
    finally:
        for batch in session.query(CatalogImportBatch).filter_by(
                source_filename=f"KATALOG live_{tag}.csv").all():
            session.query(CatalogProduct).filter_by(
                import_batch_id=batch.id).delete()
            session.delete(batch)
        session.commit()
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_datanorm_inactive_reimport_keeps_the_live_batch(tmp_path):
    from app.db import SessionLocal
    from app.models import CatalogImportBatch, CatalogProduct
    from scripts import import_datanorm
    path = tmp_path / "DATANORM.001"
    path.write_bytes(("A;N;ART1;;Kugelhahn DN25;;1;0;Stck;5521;RG1;WG1;\n")
                     .encode("cp850"))
    source = "DATANORM DATANORM.001"
    session = SessionLocal()
    try:
        before = {b.id for b in session.query(CatalogImportBatch).filter_by(
            source_filename=source)}
        import_datanorm.run([path], activate=True)
        import_datanorm.run([path], activate=False)
        session.expire_all()
        batches = [b for b in session.query(CatalogImportBatch).filter_by(
            source_filename=source) if b.id not in before]
        assert sorted(b.active for b in batches) == [False, True]
        live = next(b for b in batches if b.active)
        (product,) = session.query(CatalogProduct).filter_by(
            import_batch_id=live.id).all()
        assert product.rabattgruppe == "RG1" and product.unit == "Stck"
    finally:
        for batch in session.query(CatalogImportBatch).filter_by(
                source_filename=source).all():
            if batch.id in before:
                continue
            session.query(CatalogProduct).filter_by(
                import_batch_id=batch.id).delete()
            session.delete(batch)
        session.commit()
        session.close()


# ------------------------------------------------------------- T-max

def test_t_max_column_becomes_the_matchers_t_max():
    for raw, expected in (("120", 120), ("120 °C", 120),
                          ("max. 120 °C", 120), ("120,5", 120.5),
                          ("bis 180 Grad", 180)):
        extra = enrich_row(article(name="Absperrklappe DN100", t_max=raw))
        assert extra["attributes"]["t_max_c"] == expected, raw
    # a range or a minimum is no maximum we may shorten to one number
    for raw in ("-10 bis 120 °C", "min. 20 °C", "heiß"):
        extra = enrich_row(article(name="Absperrklappe DN100", t_max=raw))
        assert "t_max_c" not in extra["attributes"], raw
        assert f"T-max-Spalte nicht eindeutig: {raw}" in extra["description"]
    # the name states another maximum: conflict, nothing written
    clash = enrich_row(article(name="Absperrklappe DN100 bis 130 °C",
                               t_max="120"))
    assert "t_max_c" not in clash["attributes"] and clash["conflicts"] == 1
    assert "T-max-Konflikt: Spalte 120 °C, Bezeichnung 130 °C" \
        in clash["description"]
    agree = enrich_row(article(name="Absperrklappe DN100 bis 120 °C",
                               t_max="120 °C"))
    assert agree["attributes"]["t_max_c"] == 120


def test_temperature_stating_position_auto_matches_a_generic_import(tmp_path):
    """Without a T-max column every position that states a temperature
    stayed 'Auswahl offen' against a generic-imported catalog ('T-max
    nicht im Katalog'). With it the article auto-matches — and a product
    rated below the stated temperature is excluded, never priced."""
    from app.matching import MatchingRules, match_position
    columns = {**COLUMNS, "t_max": "Tmax"}
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps({"columns": columns}), encoding="utf-8")
    path = tmp_path / "artikel.csv"
    path.write_bytes((HEADER + ";Tmax\r\n"
                      "AK-1;Absperrklappe Zwischenflansch DN100 PN16 GGG40;"
                      "100,00;;Stk;1;;;;;;;;120 °C\r\n").encode("utf-8"))
    loaded = load_mapping(mapping)
    (row,) = build_articles(read_table(path, loaded), loaded)[0]
    extra = enrich_row(row)
    product = {"id": uuid.uuid4(), "article_no": row["article_no"],
               "name": row["name"], "description": extra["description"],
               "product_family": extra["family"],
               "attributes": extra["attributes"]}
    position = {"line_no": 1, "product_family": "absperrklappe",
                "free_text": "Absperrklappe DN100 PN16 GGG40 90 °C",
                "uncertain": {},
                "specs": {"dn": 100, "pn": 16, "werkstoff": "GGG40",
                          "anschluss": "wafer", "temperatur": [None, 90]}}
    result = match_position(position, [product], MatchingRules())
    assert result.chosen and result.candidates[0].chosen
    hot = {**position, "specs": {**position["specs"],
                                 "temperatur": [None, 130]}}
    result = match_position(hot, [product], MatchingRules())
    assert not result.chosen
    assert [c.layer for c in result.candidates] == ["ausgeschlossen"]

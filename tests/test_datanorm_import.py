"""DATANORM importer semantics on synthetic fixtures (real manufacturer
files are not committed — licensing; the format knowledge lives here).
The first fixture mirrors the ARI dialect ("Merkmal: Wert" D-records),
the second the KSB dialect (D-records as long-text links, .WRG taxonomy,
deletion-flagged records, "Werkstoff:" labels). run()'s lifecycle wiring
(glob discovery, .099 overlap WARNUNG, Auslauf description notes) is
covered DB-backed — the warning branch never fires on the real snapshot
(measured zero overlap), so only a synthetic test can keep it alive."""

import pathlib

import pytest
from sqlalchemy import text

from scripts.import_datanorm import (
    auslauf_note,
    enrich,
    load_files,
    parse_datanorm,
    parse_deletions,
    parse_rabattgruppen,
    read_auslauf,
    run,
)

try:
    from app.db import engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

FIXTURE = (
    "V 211125ARGE alle Preisangaben in Euro" + " " * 80 + "04EUR\r\n"
    "T;N;d00001;;1;;Metallisch dichtendes Absperrventil;2;;mit Flanschen "
    "gem. EN 558,;\r\n"
    "T;N;d00001;;3;;Gehäuse aus Gusseisen EN-JL1040;4;;(Kurzbezeichnung: "
    "EN-GJL-250, eh. GG-25);\r\n"
    "T;N;d00001;;5;;Rückstellfeder aus 1.4310,;6;;präzise Kegelführung,;\r\n"
    # series-prose internals talk: must not poison the anschluss scan
    "T;N;d00001;;7;;nichtsteigende Spindel mit Gewinde.;;;;;\r\n"
    "A;N;2201201001911;00;ARI Zw.-Fl.-Absperrkl. ZESA 22012;DN100 "
    "PN16,Sch. Edelst.,Rasth.;1;0;PCE;12345;G31;560; ;\r\n"
    "D;N;2201201001911;1;F;;Nenndruck: PN 16;2;F;;Nennweite: DN100;\r\n"
    "D;N;2201201001911;3;F;;Gewicht: 5,1 kg;;;;;\r\n"
    "A;N;0216040052;00;ARI Druckmessstutzen DN200-400 mit;Dichtung "
    "bestellen;1;0;PR;6000;G17;560; ;\r\n"
    "A;N;1200300651;00;ARI Flanschen-CHECKO-V. 12003;DN65 PN16,1.0619 "
    "loser Kegel;1;0;PCE;9900;G41;560; ;\r\n"
    # linked long text: body material only in the T module; the 1.4310
    # spring there must NOT become the werkstoff, and the name's Flansch
    # must survive the module's "Spindel mit Gewinde"
    "A;N;3500100401;00;ARI Absperrventil 35001;DN40 Flanschausf. ohne "
    "Werkstoffangabe;1;0;PCE;7700;G41;560;d00001;\r\n"
    "D;N;3500100401;1;F;;Nenndruck: PN 16;2;F;;Nennweite: DN40;\r\n"
    # ANSI variant: D-record PN40 contradicts trade "PN20" in the text,
    # and the structured Anschlussart contradicts the name's Flansch
    "A;N;4560000151;00;ARI Kondensatableiter CONA S;DN15,PN20,EN-JS "
    "1049,R13,Flansch;1;0;PCE;8800;I82; ;\r\n"
    "D;N;4560000151;1;F;;Nenndruck: PN 40;2;F;;Nennweite: DN15;\r\n"
    "D;N;4560000151;3;F;;Anschlussart: Gewindemuffen;;;;;\r\n"
    # structured Anschlussart with a silent name -> highest evidence tier
    "A;N;1234500991;00;ARI Absperrventil 12345;DN25 "
    "PN16,EN-JL1040;1;0;PCE;5500;G41;560; ;\r\n"
    "D;N;1234500991;1;F;;Nenndruck: PN 16;2;F;;Anschlussart: "
    "Schweißmuffen;\r\n"
    "D;N;1234500991;3;F;;Kegelausf.: PTFE weich;4;F;;max. Temp.: 200 "
    "Grad C;\r\n"
    # silent name, clean series text -> longtext fallback tier
    "T;N;d00002;;1;;Metallisch dichtend,;2;;mit Flanschen gem. EN 558.;\r\n"
    "A;N;7770000101;00;ARI Rückschlagventil 77700;DN50 "
    "PN16;1;0;PCE;4400;G41;560;d00002;\r\n"
)
RAB = (
    "V 211125ARGE alle Preisangaben in Euro" + " " * 80 + "04EUR\r\n"
    "R;;G31;1;0;ARI ZESA Grauguss;\r\n"
    "R;;G41;1;0;ARI CHECKO-V Sphäroguss PN16;\r\n"
)


KSB_FIXTURE = (
    "V 220726Artikel und Preise" + " " * 80 + "04EUR\r\n"
    "T;N;T10001;;1;;Absperrschieber mit Handrad,;2;;Werkstoff: "
    "EN-GJL-250;\r\n"
    "T;N;T10002;;1;;passend zu BOA-H,;2;;mit Flanschen nach EN 1092;\r\n"
    # KSB dialect: A-flag "A" (Änderung), unit Stck, WRG code in field 11
    "A;A;05001;30;KSB Absperrschieber STAAL 40;PN 16, DN 150;1;0;Stck;"
    "12000;15;AS;T10001;\r\n"
    # D-record as long-text LINK (field 4 = "T"), not "Merkmal: Wert"
    "D;A;05001;1;T;T10002;;;;;;\r\n"
    # deletion record: no article data, must be skipped
    "A;L;09999;;;;;;;;;;;\r\n"
)
KSB_FIXTURE_2 = (
    "V 220726Artikel und Preise" + " " * 80 + "04EUR\r\n"
    "A;A;06001;30;KSB Membranventil SISTO-16;DN 25, PN 16, EN-JS1030;1;0;"
    "Stck;9000;22;AVM; ;\r\n"
)
KSB_WRG = (
    "V 220726Warengruppen" + " " * 80 + "04EUR\r\n"
    "S;;AS;22_Absperrschieber;;;\r\n"
    "S;;AS;;ST;STAAL, Absperrschieber;\r\n"
    "S;;AVM;21_Absperr-Membranventile;;;\r\n"
)


def write_fixture(tmp_path) -> pathlib.Path:
    path = tmp_path / "DATANORM.001"
    path.write_bytes(FIXTURE.encode("cp850"))
    (tmp_path / "DATANORM.RAB").write_bytes(RAB.encode("cp850"))
    return path


def write_ksb_fixture(tmp_path) -> tuple:
    p1 = tmp_path / "DATANORM.001"
    p2 = tmp_path / "DATANORM.002.001"
    p1.write_bytes(KSB_FIXTURE.encode("cp850"))
    p2.write_bytes(KSB_FIXTURE_2.encode("cp850"))
    (tmp_path / "DATANORM.RAB").write_bytes(RAB.encode("cp850"))
    (tmp_path / "DATANORM.WRG").write_bytes(KSB_WRG.encode("cp850"))
    return p1, p2


def test_parse_articles_prices_and_dimensions(tmp_path):
    articles = parse_datanorm(write_fixture(tmp_path))
    assert len(articles) == 7
    zesa = articles[0]
    assert zesa["article_no"] == "2201201001911"
    assert float(zesa["list_price"]) == 123.45   # cents -> EUR
    assert "Nennweite: DN100" in zesa["dimensions"]
    assert "Nenndruck: PN 16" in zesa["dimensions"]


def test_enrichment_prefers_structured_dimensions(tmp_path):
    path = write_fixture(tmp_path)
    articles = parse_datanorm(path)
    groups = parse_rabattgruppen(path.parent / "DATANORM.RAB")
    zesa = enrich(articles[0], groups)
    assert zesa["family"] == "absperrklappe"      # via ZESA line name
    assert zesa["attributes"]["dn"] == 100        # from D-record
    assert zesa["attributes"]["pn"] == 16
    assert "ARI ZESA Grauguss" in zesa["description"]


def test_accessory_with_dn_range_stays_unattributed(tmp_path):
    path = write_fixture(tmp_path)
    articles = parse_datanorm(path)
    accessory = enrich(articles[1], {})
    assert accessory["family"] is None            # Dichtung = accessory
    assert "dn" not in accessory["attributes"]    # DN200-400 is a range


def test_material_from_wnr_in_text(tmp_path):
    path = write_fixture(tmp_path)
    articles = parse_datanorm(path)
    checko = enrich(articles[2], {})
    assert checko["family"] == "rueckschlagventil"
    assert checko["attributes"]["werkstoff"] == "1.0619"
    assert checko["attributes"]["dn"] == 65
    assert checko["attributes"]["anschluss"] == "flansch"   # "Flanschen-"


def test_longtext_gehaeuse_clause_supplies_werkstoff(tmp_path):
    """T-module linked via A-field-12: the Gehäuse clause resolves the
    body material; the 1.4310 spring in the same module must not."""
    path = write_fixture(tmp_path)
    articles = parse_datanorm(path)
    ventil = next(a for a in articles if a["article_no"] == "3500100401")
    assert ventil["longtext_segments"]          # linkage worked
    extra = enrich(ventil, {"G41": "ARI CHECKO-V Sphäroguss PN16"})
    assert extra["attributes"]["werkstoff"] == "GG25"       # EN-JL1040
    # name tier: "Flanschausf." wins although the series prose also says
    # "Spindel mit Gewinde" — internals talk never poisons the name
    assert extra["attributes"]["anschluss"] == "flansch"
    assert extra["attributes"]["pn"] == 16                  # no conflict
    assert "Gehäuse aus Gusseisen" in extra["description"]


def test_anschluss_evidence_hierarchy(tmp_path):
    """Structured Anschlussart > name > series long text; a poisoned
    series text still resolves through the higher tiers."""
    path = write_fixture(tmp_path)
    articles = {a["article_no"]: a for a in parse_datanorm(path)}
    # tier 1: structured D-record, name silent
    ventil = enrich(articles["1234500991"], {})
    assert ventil["attributes"]["anschluss"] == "schweiss"  # Schweißmuffen
    # tier 3: silent name, clean series text
    rueckschlag = enrich(articles["7770000101"], {})
    assert rueckschlag["attributes"]["anschluss"] == "flansch"


def test_anschluss_conflict_flagged_never_guessed(tmp_path):
    """Structured 'Anschlussart: Gewindemuffen' vs 'Flansch' in the name:
    no attribute, visible conflict note — like the PN conflicts."""
    path = write_fixture(tmp_path)
    articles = parse_datanorm(path)
    cona = next(a for a in articles if a["article_no"] == "4560000151")
    extra = enrich(cona, {})
    assert "anschluss" not in extra["attributes"]
    assert extra["anschluss_conflict"] == ("Anschluss-Konflikt: "
                                           "strukturiert IG, Kurztext "
                                           "flansch")
    assert extra["anschluss_conflict"] in extra["description"]


def test_ksb_dialect(tmp_path):
    """KSB: deletion records skipped, D-record long-text LINKS merged,
    'Werkstoff:' label tier, WRG taxonomy as family evidence, multi-file
    load into one article list."""
    p1, p2 = write_ksb_fixture(tmp_path)
    articles, rab, wrg = load_files([p1, p2])
    assert len(articles) == 2                      # A;L skipped
    # RAB discovery asserted by CONTENT: on Linux only the uppercase
    # DATANORM.RAB fallback can populate this — an unasserted rab would
    # let the fallback be deleted as "redundant" (dead code on NTFS)
    assert rab == {"G31": "ARI ZESA Grauguss",
                   "G41": "ARI CHECKO-V Sphäroguss PN16"}
    assert wrg == {"AS": "22_Absperrschieber",
                   "AVM": "21_Absperr-Membranventile"}
    schieber = articles[0]
    # both the A-linked and the D-linked module texts are present
    joined = " ".join(schieber["longtext_segments"])
    assert "Werkstoff: EN-GJL-250" in joined
    assert "mit Flanschen nach EN 1092" in joined
    extra = enrich(schieber, rab, wrg)
    assert extra["family"] == "absperrschieber"    # via WRG taxonomy
    assert extra["attributes"]["werkstoff"] == "GG25"   # "Werkstoff:" label
    assert extra["attributes"]["anschluss"] == "flansch"  # linked module
    assert extra["attributes"]["dn"] == 150
    assert extra["attributes"]["pn"] == 16
    membran = enrich(articles[1], rab, wrg)
    assert membran["family"] == "membranventil"    # WRG + name agree
    assert membran["attributes"]["werkstoff"] == "GGG40"  # EN-JS1030


def test_dual_pn_rating_becomes_list_never_first_number(tmp_path):
    """'PN 25/40' in an article NAME is a dual rating -> pn list [25, 40].
    The old single-PN regex silently stored 25 (the first number) — a
    PN40 inquiry would have missed a valve that satisfies PN40. Group
    names ('Grauguss PN6/PN16') stay series ranges: no pn."""
    dual = {"article_no": "07001", "name":
            "KSB Absperrschieber STAAL 40 AKD PN 25/40, DN 150",
            "rabattgruppe": "", "warengruppe": "AS",
            "dimensions": [], "longtext_segments": []}
    extra = enrich(dual, {})
    assert extra["attributes"]["pn"] == [25, 40]
    assert extra["pn_conflict"] is None
    ranged = {"article_no": "07002", "name": "ARI CHECKO-V DN65",
              "rabattgruppe": "G41", "warengruppe": "",
              "dimensions": [], "longtext_segments": []}
    extra = enrich(ranged, {"G41": "ARI CHECKO-V Grauguss PN6/PN16"})
    assert "pn" not in extra["attributes"]      # series range, not rating
    # structured PN within the dual-rated name: consistent, no conflict
    both = {"article_no": "07003", "name": "KSB Ventil BOA-H PN 10/16 DN50",
            "rabattgruppe": "", "warengruppe": "",
            "dimensions": ["Nenndruck: PN 16"], "longtext_segments": []}
    extra = enrich(both, {})
    assert extra["attributes"]["pn"] == 16      # structured wins, no flag
    assert extra["pn_conflict"] is None


def test_wrg_taxonomy_outranks_name_keywords(tmp_path):
    """The manufacturer's own taxonomy is the most authoritative family
    evidence — it wins over name keywords when both are present."""
    p1, _ = write_ksb_fixture(tmp_path)
    articles = parse_datanorm(p1)
    schieber = articles[0]
    extra = enrich(schieber, {}, {"AS": "20_Absperrklappen"})
    assert extra["family"] == "absperrklappe"


def test_deletions_and_auslauf_lifecycle(tmp_path):
    """KSB lifecycle data: .099 deletion records parse to article-number
    sets (and never become articles), the Auslaufartikel workbook maps
    phase-out articles to date + successor for the description note."""
    p099 = tmp_path / "DATANORM.099.001"
    p099.write_bytes((
        "V 220726Löschungen" + " " * 80 + "04EUR\r\n"
        "A;L;05119790;;;;;;;;;;;\r\n"
        "A;L;05119791;;;;;;;;;;;\r\n").encode("cp850"))
    assert parse_deletions(p099) == {"05119790", "05119791"}
    assert parse_datanorm(p099) == []           # no garbage articles

    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Artikelnummer", "Kurztext1", "Kurztext2", "EAN",
               "Verarbeitungskz", "Auslaufdatum", "Nachfolgeartikelnummer"])
    ws.append(["01712501", "KSB Leitungssatz", "", "", "A",
               "2026-03-30", "01799999"])
    ws.append(["01712502", "KSB Leitungssatz", "", "", "A",
               "2026-03-30", ""])
    xlsx = tmp_path / "Auslaufartikel_test.xlsx"
    wb.save(xlsx)
    entries = read_auslauf(xlsx)
    assert entries["01712501"] == ("2026-03-30", "01799999")
    assert auslauf_note(entries["01712501"]) == (
        "Auslaufartikel (Auslaufdatum 2026-03-30), Nachfolger: 01799999")
    assert auslauf_note(entries["01712502"]) == (
        "Auslaufartikel (Auslaufdatum 2026-03-30)")


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_run_wires_lifecycle_data_into_the_batch(tmp_path):
    """The wiring no unit test reaches: glob discovery of .099/xlsx next
    to the first file, the deleted-but-present WARNUNG in batch.notes
    (warn, never suppress), the Auslauf note on the product description,
    and inactive-by-default."""
    from app.db import SessionLocal
    from app.models import CatalogImportBatch, CatalogProduct

    p1, p2 = write_ksb_fixture(tmp_path)
    (tmp_path / "DATANORM.099.001").write_bytes((
        "V 220726Löschungen" + " " * 80 + "04EUR\r\n"
        "A;L;05001;;;;;;;;;;;\r\n").encode("cp850"))    # overlaps 05001!
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.append(["Artikelnummer", "Kurztext1", "Kurztext2", "EAN",
                      "Verarbeitungskz", "Auslaufdatum",
                      "Nachfolgeartikelnummer"])
    wb.active.append(["06001", "KSB Membranventil", "", "", "A",
                      "2026-03-30", "06099"])
    wb.save(tmp_path / "Auslaufartikel_test.xlsx")

    run([p1, p2], activate=False)
    session = SessionLocal()
    try:
        batch = session.query(CatalogImportBatch).filter_by(
            source_filename="DATANORM DATANORM.001+DATANORM.002.001"
        ).one()
        assert batch.active is False
        assert "WARNUNG: 1 Artikel" in batch.notes
        products = {p.article_no: p for p in session.query(
            CatalogProduct).filter_by(import_batch_id=batch.id)}
        assert "05001" in products              # warned, never suppressed
        assert ("Auslaufartikel (Auslaufdatum 2026-03-30), "
                "Nachfolger: 06099") in products["06001"].description
        # A-record field 10 lands on the product: the scope key of
        # Rabattgruppe price rules (it used to be parsed and dropped)
        assert products["05001"].rabattgruppe == "15"
        assert products["06001"].rabattgruppe == "22"
        assert products["05001"].unit == "Stck"
    finally:
        session.query(CatalogProduct).filter_by(
            import_batch_id=batch.id).delete()
        session.query(CatalogImportBatch).filter_by(id=batch.id).delete()
        session.commit()
        session.close()


def test_subvariant_attributes_stored(tmp_path):
    """Structured sub-variant Merkmale and the CONA R-code become extra
    attributes — not matcher vocabulary, but open-set discriminators."""
    path = write_fixture(tmp_path)
    articles = {a["article_no"]: a for a in parse_datanorm(path)}
    ventil = enrich(articles["1234500991"], {})
    assert ventil["attributes"]["kegelausfuehrung"] == "PTFE weich"
    assert ventil["attributes"]["max_temp"] == "200 Grad C"
    cona = enrich(articles["4560000151"], {})
    assert cona["attributes"]["regler"] == "R13"    # from the name


TEMP_FIXTURE = (
    "V 211125ARGE alle Preisangaben in Euro" + " " * 80 + "04EUR\r\n"
    # the three real ARI spellings of a temperature rating that is not
    # 'max. Temp.' (95x / 1x / 10x in the public file)
    "A;N;8800000101;00;ARI Absperrventil 88000;DN50 "
    "PN16,EN-JL1040;1;0;PCE;5500;G41;560; ;\r\n"
    "D;N;8800000101;1;F;;Nenndruck: PN 16;2;F;;Temp.-Grenze: - 10 bis + "
    "130 Grad C;\r\n"
    "A;N;8800000102;00;ARI Absperrventil 88000;DN65 "
    "PN16,EN-JL1040;1;0;PCE;5600;G41;560; ;\r\n"
    "D;N;8800000102;1;F;;Temp.Grenze:-10 bis 80 Grad C;;;;;\r\n"
    "A;N;8800000103;00;ARI Absperrventil 88000;DN80 "
    "PN40,1.0619;1;0;PCE;9900;G41;560; ;\r\n"
    "D;N;8800000103;1;F;;Mediumtemperatur: -10 bis + 350 Grad C;;;;;\r\n"
)


def test_temperature_limit_merkmale_reach_the_matcher(tmp_path):
    """'Temp.-Grenze' / 'Temp.Grenze' / 'Mediumtemperatur' used to be
    dropped: those articles had an unknown T-max, so every temperature-
    stating inquiry stayed open on them. Imported verbatim as extra
    attributes, the matcher reads them as binding limits."""
    from app.matching import MatchingRules, product_temperature
    path = tmp_path / "DATANORM.001"
    path.write_bytes(TEMP_FIXTURE.encode("cp850"))
    enriched = {a["article_no"]: enrich(a, {})
                for a in parse_datanorm(path)}
    grenze = enriched["8800000101"]["attributes"]
    assert grenze["temp_grenze"] == "- 10 bis + 130 Grad C"
    assert grenze["pn"] == 16                     # the other cell survives
    assert (enriched["8800000102"]["attributes"]["temp_grenze"]
            == "-10 bis 80 Grad C")
    assert (enriched["8800000103"]["attributes"]["medium_temp"]
            == "-10 bis + 350 Grad C")
    limits = {art: product_temperature(
        {"attributes": e["attributes"], "family": e["family"]},
        MatchingRules()) for art, e in enriched.items()}
    assert (limits["8800000101"]["hi"], limits["8800000101"]["lo"]) \
        == (130, -10)
    assert limits["8800000102"]["hi"] == 80
    assert limits["8800000103"]["hi"] == 350


def test_abbreviated_family_and_anschluss(tmp_path):
    """ARI abbreviations: 'Zw.-Fl.-Absperrkl.' resolves family AND wafer
    without the ZESA line map; 'Absperrv.' resolves EURO-WEDI names."""
    path = write_fixture(tmp_path)
    articles = parse_datanorm(path)
    zesa = enrich(articles[0], {})
    assert zesa["family"] == "absperrklappe"        # "Absperrkl."
    assert zesa["attributes"]["anschluss"] == "wafer"   # "Zw.-Fl."
    euro = {"article_no": "1007000151", "name":
            "ARI Flanschen-Absperrv. EURO-WEDI 10070 DN15,PN6,EN-JL1040",
            "rabattgruppe": "", "dimensions": [], "longtext_segments": []}
    extra = enrich(euro, {})
    assert extra["family"] == "absperrventil"
    assert extra["attributes"]["anschluss"] == "flansch"
    assert extra["attributes"]["werkstoff"] == "GG25"


def test_pn_conflict_flagged_never_guessed(tmp_path):
    """Structured PN40 vs trade 'PN20' (ANSI Class 150) in the text:
    no pn attribute, visible conflict note."""
    path = write_fixture(tmp_path)
    articles = parse_datanorm(path)
    cona = next(a for a in articles if a["article_no"] == "4560000151")
    extra = enrich(cona, {})
    assert "pn" not in extra["attributes"]
    assert extra["pn_conflict"] == ("PN-Konflikt: strukturiert PN40, "
                                    "Kurztext PN20")
    assert extra["pn_conflict"] in extra["description"]
    assert extra["attributes"]["werkstoff"] == "GGG40.3"    # "EN-JS 1049"
    assert extra["attributes"]["dn"] == 15
    assert extra["family"] == "kondensatableiter"


def test_accessory_articles_never_take_the_valve_family():
    """The harvest side blocks a family when an accessory head precedes
    the family term; the CATALOG side did not, so 'Dichtungssatz für
    Absperrklappe DN100' entered as a full absperrklappe with dn=100 and
    the matcher could auto-choose a gasket set as the valve."""
    def family_of(name):
        return enrich({"name": name, "rabattgruppe": "", "dimensions": [],
                       "longtext_segments": []}, {}, {}).get("family")

    for accessory in ("Dichtungssatz für Absperrklappe DN100",
                      "Ersatzdichtung Kugelhahn DN25",
                      "Antrieb für Absperrklappe DN80",
                      "Montageschlüssel für Kugelhahn DN25"):
        assert family_of(accessory) is None, accessory

    # the valve itself is untouched — and so is a valve SOLD WITH an
    # actuator, where the accessory word follows the family term
    assert family_of("Absperrklappe DN100 PN16 GGG40") == "absperrklappe"
    assert family_of("Kugelhahn DN25 PN40 Edelstahl") == "kugelhahn"
    assert family_of("Absperrklappe mit Antrieb DN80 PN16") == "absperrklappe"


def test_preiseinheit_scales_the_list_price(tmp_path):
    """DATANORM field 7 says what the price refers to (per 1/10/100/
    1000). Ignoring it gave a supplier using anything but per-1 list
    prices 10-1000x too high in customer-facing quotes. An UNKNOWN code
    leaves the article unpriced rather than silently assumed per-1.

    Both real files we hold ship PE=0 only, so this stays latent —
    which is exactly why it needs a pin.
    """
    from decimal import Decimal

    def price_for(pe):
        path = tmp_path / f"pe{pe or 'blank'}.001"
        path.write_bytes(
            (f"A;N;ART1;;Kugelhahn DN25;;1;{pe};Stck;5521;RG1;WG1;LT1\n")
            .encode("cp850"))
        return parse_datanorm(path)[0]["list_price"]

    assert price_for("0") == Decimal("55.21")
    assert price_for("1") == Decimal("55.21")
    assert price_for("2") == Decimal("5.521")
    assert price_for("3") == Decimal("0.5521")
    assert price_for("4") == Decimal("0.05521")
    assert price_for("9") is None          # unknown code: never guessed

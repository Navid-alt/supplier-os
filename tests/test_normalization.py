"""Normalization is the shared vocabulary of grader and runtime — every rule
here is simultaneously an eval-grading rule and a validation rule, so the
cases below are the de-facto spec. Grouped per field, table-driven, heavy on
the German trade slang the golden cases will contain."""

from datetime import date
from decimal import Decimal

import pytest

from app.normalization import (
    AMBIGUOUS,
    DN_SERIES,
    OK,
    PAIR_FIELDS,
    PN_SERIES,
    UNPARSED,
    address_key,
    format_temperatur,
    normalize,
    normalize_anschluss,
    normalize_date,
    normalize_dn,
    normalize_medium,
    normalize_pn,
    normalize_quantity,
    normalize_temperatur,
    normalize_werkstoff,
    parse_address,
)

REF = date(2026, 7, 18)  # inquiry receipt date used for all date cases


def ok(norm, value):
    assert norm.status == OK, f"{norm.raw!r}: {norm.status} {norm.candidates}"
    assert norm.value == value, f"{norm.raw!r}: {norm.value!r} != {value!r}"


def ambiguous(norm, *candidates):
    assert norm.status == AMBIGUOUS, f"{norm.raw!r}: {norm.status}"
    assert set(norm.candidates) == set(candidates), norm.candidates


def unparsed(norm):
    assert norm.status == UNPARSED, f"{norm.raw!r}: {norm.status} {norm.value!r}"


# ------------------------------------------------------------------ DN

@pytest.mark.parametrize("text,dn", [
    ("DN50", 50), ("dn 50", 50), ("DN 50", 50), ("Nennweite 65", 65),
    ("NW80", 80), ("nw 80", 80), ("50", 50), (50, 50), ("50 mm", 50),
    ('2"', 50), ("2 Zoll", 50), ("2 zoll", 50), ("2in", 50), ("2 in.", 50),
    ('1/2"', 15), ("3/4 Zoll", 20), ('1 1/2"', 40), ("1 1/4 Zoll", 32),
    ('6"', 150), ('8"', 200),
])
def test_dn_parses(text, dn):
    ok(normalize_dn(text), dn)


def test_dn_permissive_parse_strict_series():
    """Parser accepts DN47; the standard series is validation's concern."""
    n = normalize_dn("DN47")
    ok(n, 47)
    assert n.value not in DN_SERIES
    assert 50 in DN_SERIES and 500 in DN_SERIES


@pytest.mark.parametrize("text", ["", "groß", "DN", '5/7"', "zoll", "1/0 Zoll"])
def test_dn_garbage_unparsed(text):
    unparsed(normalize_dn(text))


# ------------------------------------------------------------------ PN

@pytest.mark.parametrize("text,pn", [
    ("PN16", 16), ("pn 16", 16), ("16", 16), (16, 16), ("PN40", 40),
    ("16 bar", 16), ("PN 2,5", 2.5), ("2.5", 2.5), ("PN6", 6),
])
def test_pn_parses(text, pn):
    ok(normalize_pn(text), pn)


def test_pn_integral_values_are_ints():
    assert isinstance(normalize_pn("PN16").value, int)
    assert isinstance(normalize_pn("PN 2,5").value, float)
    assert 2.5 in PN_SERIES and 16 in PN_SERIES


@pytest.mark.parametrize("text", ["Class 150", "ANSI Class 300", "150 lbs",
                                  "hoch", ""])
def test_pn_no_silent_ansi_conversion(text):
    """ANSI classes are recognized pressure statements but never converted —
    inexact mappings get flagged, not guessed."""
    unparsed(normalize_pn(text))


def test_pn_dual_rating_gives_candidate_pair():
    """Dual-class ratings ('PN10/16', KSB catalog style) satisfy both
    classes -> candidate pair, resolved against catalog reality."""
    ambiguous(normalize_pn("PN10/16"), 10, 16)
    ambiguous(normalize_pn("PN 25/40"), 25, 40)
    ambiguous(normalize_pn("PN6/PN16"), 6, 16)
    ok(normalize_pn("PN16/16"), 16)


@pytest.mark.parametrize("text", ["1/2", "3/4", "0/16", "150/300",
                                  "PN 20/50"])
def test_pn_off_series_pairs_stay_unparsed(text):
    """Parser-generated candidate pairs must be valid by construction
    (gap_check's enum VERIFY skips lists): inch fractions and ANSI-style
    pairs stay unparsed-and-flagged, never silently-stated pn."""
    unparsed(normalize_pn(text))


# ------------------------------------------------------------------ Werkstoff

@pytest.mark.parametrize("text,wnr", [
    ("1.4408", "1.4408"), ("1,4408", "1.4408"), ("1.4571", "1.4571"),
    ("316L", "1.4404"), ("AISI 316", "1.4401"), ("304", "1.4301"),
    ("GGG40", "GGG40"), ("GGG 40", "GGG40"), ("ggg40", "GGG40"),
    ("EN-GJS-400-15", "GGG40"), ("0.7040", "GGG40"), ("EN-JS1030", "GGG40"),
    ("GGG40.3", "GGG40.3"), ("GGG-40.3", "GGG40.3"), ("GGG 40.3", "GGG40.3"),
    ("EN-JS1049", "GGG40.3"), ("EN-JS 1049", "GGG40.3"),
    ("EN-GJS-400-18-LT", "GGG40.3"), ("0.7043", "GGG40.3"),
    ("GG25", "GG25"), ("EN-GJL-250", "GG25"), ("0.6025", "GG25"),
    ("EN-JL1040", "GG25"), ("EN-JS1050", "GGG50"),
    ("Messing", "CW617N"), ("Ms58", "CW617N"), ("Rotguss", "CC491K"),
    ("Rg5", "CC491K"), ("St37", "1.0038"), ("S235JR", "1.0038"),
    ("C22.8", "1.0460"), ("P250GH", "1.0460"), ("GS-C25", "1.0619"),
    ("Teflon", "PTFE"), ("PTFE", "PTFE"), ("Viton", "FKM"), ("EPDM", "EPDM"),
])
def test_werkstoff_resolves_single(text, wnr):
    ok(normalize_werkstoff(text), wnr)


def test_werkstoff_family_terms_stay_ambiguous():
    """Unqualified family words flag instead of guessing a grade."""
    ambiguous(normalize_werkstoff("V4A"), "1.4404", "1.4408")
    ambiguous(normalize_werkstoff("v4a"), "1.4404", "1.4408")
    ambiguous(normalize_werkstoff("V2A"), "1.4301", "1.4307")
    ambiguous(normalize_werkstoff("Edelstahl"),
              "1.4301", "1.4307", "1.4404", "1.4408")
    ambiguous(normalize_werkstoff("Niro"),
              "1.4301", "1.4307", "1.4404", "1.4408")
    ambiguous(normalize_werkstoff("Sphäroguss"), "GGG40", "GGG40.3", "GGG50")
    ambiguous(normalize_werkstoff("Grauguss"), "GG20", "GG25")
    ambiguous(normalize_werkstoff("Stahl"), "1.0460", "1.0619")


@pytest.mark.parametrize("text", ["", "Holz", "4408", "1.44", "superlegierung"])
def test_werkstoff_garbage_unparsed(text):
    unparsed(normalize_werkstoff(text))


# ------------------------------------------------------------------ Anschluss

@pytest.mark.parametrize("text,canon", [
    ("wafer", "wafer"), ("Zwischenflansch", "wafer"), ("ZF", "wafer"),
    ("Zwischenflanschausführung", "wafer"),
    ("Zwischenflanscharmatur", "wafer"),
    ("Lug", "lug"), ("Gewindeaugen", "lug"),
    ("Flansch", "flansch"), ("geflanscht", "flansch"),
    ("Flanschanschluss", "flansch"),
    ("IG", "IG"), ("Innengewinde", "IG"), ("Muffe", "IG"), ("IG/IG", "IG"),
    ("Rp", "IG"),
    ("AG", "AG"), ("Außengewinde", "AG"), ("Aussengewinde", "AG"),
    ("Anschweißenden", "schweiss"), ("Schweißenden", "schweiss"),
])
def test_anschluss_resolves(text, canon):
    ok(normalize_anschluss(text), canon)


def test_anschluss_bare_gewinde_is_ambiguous():
    ambiguous(normalize_anschluss("Gewinde"), "IG", "AG")


@pytest.mark.parametrize("text", ["", "geklemmt", "Kamera"])
def test_anschluss_garbage_unparsed(text):
    unparsed(normalize_anschluss(text))


# ------------------------------------------------------------------ Quantity

@pytest.mark.parametrize("text,qty,unit", [
    ("20 Stk", 20, "Stk"), ("20 Stück", 20, "Stk"), ("8 St.", 8, "Stk"),
    ("12 Stck", 12, "Stk"), ("20x", 20, "Stk"), ("x20", 20, "Stk"),
    ("je 5", 5, "Stk"), ("ca. 20 Stk", 20, "Stk"), ("7", 7, "Stk"),
    (7, 7, "Stk"), ("1.000 Stk", 1000, "Stk"),
    ("1,5 m", Decimal("1.5"), "m"), ("10 lfm", 10, "m"),
    ("3 Paar", 3, "Paar"), ("2 Sätze", 2, "Satz"), ("1 Satz", 1, "Satz"),
])
def test_quantity_parses(text, qty, unit):
    n = normalize_quantity(text)
    ok(n, (Decimal(qty), unit))


def test_quantity_german_number_conventions():
    assert normalize_quantity("1.000 Stk").value[0] == Decimal(1000)
    assert normalize_quantity("1.000,5 m").value[0] == Decimal("1000.5")
    assert normalize_quantity("2,5 m").value[0] == Decimal("2.5")


@pytest.mark.parametrize("text", ["", "einige", "20 Kartons", "viele Stk"])
def test_quantity_garbage_unparsed(text):
    unparsed(normalize_quantity(text))


@pytest.mark.parametrize("text,qty,unit", [
    ("zwei Stück", 2, "Stk"), ("drei", 3, "Stk"), ("ein Stück", 1, "Stk"),
    ("Eine", 1, "Stk"), ("fünf Stk", 5, "Stk"), ("zwölf", 12, "Stk"),
    ("je zwei Stück", 2, "Stk"), ("ca. zehn Stk", 10, "Stk"),
    ("zwei (2) Stück", 2, "Stk"), ("zwei Paar", 2, "Paar"),
    ("ein Dutzend", 12, "Stk"), ("zwei Dutzend", 24, "Stk"),
    ("Dutzend", 12, "Stk"), ("three pcs", 3, "Stk"), ("3 pc", 3, "Stk"),
    ("5 pieces", 5, "Stk"),
])
def test_quantity_number_words_parse(text, qty, unit):
    """The extractor copies a quantity verbatim; 'zwei Stück' used to come
    back unparsed and the gap stage asked the customer for a quantity
    they had stated (an over-ask under the ratified metric)."""
    ok(normalize_quantity(text), (Decimal(qty), unit))


@pytest.mark.parametrize("text", [
    "zwei (3) Stück",     # two numbers that disagree
    "ein paar",           # one pair, or 'a few'?
    "2 VE",               # a Verpackungseinheit is not a piece count
    "drei Kartons",
])
def test_quantity_words_never_guess(text):
    unparsed(normalize_quantity(text))


# ------------------------------------------------------------------ Dates

@pytest.mark.parametrize("text,start,end", [
    ("KW 32", "2026-08-03", "2026-08-09"),
    ("kw32", "2026-08-03", "2026-08-09"),
    ("bis KW 32", "2026-08-03", "2026-08-09"),
    ("Lieferung bis KW 32", "2026-08-03", "2026-08-09"),
    ("in der KW 32", "2026-08-03", "2026-08-09"),
    ("KW 32/2026", "2026-08-03", "2026-08-09"),
    ("KW 3", "2027-01-18", "2027-01-24"),        # past weeks roll forward
    ("Ende Juli", "2026-07-21", "2026-07-31"),
    ("Mitte Juli", "2026-07-11", "2026-07-20"),  # end >= ref keeps the year
    ("Anfang Juli", "2027-07-01", "2027-07-10"), # fully past -> next year
    ("Ende August", "2026-08-21", "2026-08-31"),
    ("August", "2026-08-01", "2026-08-31"),
    ("März", "2027-03-01", "2027-03-31"),
    ("Ende Juli 2026", "2026-07-21", "2026-07-31"),
    ("15.08.", "2026-08-15", "2026-08-15"),
    ("15.08.2026", "2026-08-15", "2026-08-15"),
    ("15.8.26", "2026-08-15", "2026-08-15"),
    ("am 15.08.", "2026-08-15", "2026-08-15"),
    ("01.03.", "2027-03-01", "2027-03-01"),      # past date rolls forward
])
def test_date_parses(text, start, end):
    ok(normalize_date(text, REF), (start, end))


@pytest.mark.parametrize("text", ["sofort", "ASAP", "schnellstmöglich",
                                  "ab Lager", "umgehend", "sofort ab Lager",
                                  "Lieferung sofort ab Lager"])
def test_date_asap_becomes_ref_date(text):
    ok(normalize_date(text, REF), (REF.isoformat(), REF.isoformat()))


def test_date_iso_canonical_round_trips():
    """Our own canonical output must be re-consumable (labels, replays)."""
    ok(normalize_date("2026-08-24", REF), ("2026-08-24", "2026-08-24"))
    unparsed(normalize_date("2026-13-24", REF))


def test_werkstoff_lv_material_clauses():
    """LV/Ausschreibung pattern: body + disc materials in one clause. The
    specific term wins; conflicting specifics stay flagged."""
    ok(normalize_werkstoff(
        "Gehäuse aus Sphäroguss EN-GJS-400-15, Scheibe Edelstahl"), "GGG40")
    ok(normalize_werkstoff("Gehäuse aus EN-GJL-250 mit Grundanstrich"),
       "GG25")
    ambiguous(normalize_werkstoff("Gehäuse aus Sphäroguss"),
              "GGG40", "GGG40.3", "GGG50")
    # two conflicting specific materials -> flag, never guess
    unparsed(normalize_werkstoff("GGG40 oder GG25 je nach Verfügbarkeit"))


def test_werkstoff_embedded_in_prose():
    """Customers write 'Edelstahl 1.4408'; slashes give the candidate set."""
    ok(normalize_werkstoff("Edelstahl 1.4408"), "1.4408")
    ok(normalize_werkstoff("Werkstoff 0.7040 (Sphäroguss)"), "GGG40")
    ambiguous(normalize_werkstoff("1.4404/1.4408"), "1.4404", "1.4408")
    ambiguous(normalize_werkstoff("V4A (1.4404 oder 1.4408)"),
              "1.4404", "1.4408")
    # embedded trade term in prose -> same set as the bare word
    ambiguous(normalize_werkstoff("Edelstahl massiv"),
              "1.4301", "1.4307", "1.4404", "1.4408")


def test_werkstoff_agreeing_vague_terms_intersect():
    """'Edelstahl V4A': two vague terms whose candidate sets overlap —
    the intersection is the honest narrowing (the V4A pair), never a
    conflict; disjoint vague sets stay flagged."""
    ambiguous(normalize_werkstoff("Edelstahl V4A"), "1.4404", "1.4408")
    ambiguous(normalize_werkstoff("Scheibe aus Niro V2A"),
              "1.4301", "1.4307")
    ambiguous(normalize_werkstoff("Gehäuse Sphäroguss bzw. Gusseisen"),
              "GGG40", "GGG40.3", "GGG50")
    unparsed(normalize_werkstoff("Edelstahl oder Grauguss nach Wahl"))


def test_werkstoff_catalog_designation_clauses():
    """Manufacturer catalog language (ARI DATANORM): EN numeric
    designations in prose, spaced spellings, and full designations whose
    substrings must not double-count ("gjs-400" inside 400-18-LT)."""
    ok(normalize_werkstoff("Gehäuse aus Gusseisen EN-JL1040"), "GG25")
    ok(normalize_werkstoff(
        "Gehäuse aus Sphäroguss EN-JS 1049 (GGG-40.3)"), "GGG40.3")
    ok(normalize_werkstoff("Gehäuse EN-GJS-400-18-LT, Grundanstrich"),
       "GGG40.3")
    # the ARI short-text style: designation glued to other tokens
    ok(normalize_werkstoff(
        "Absperrkl. ZESA DN100 PN16, EN-JL1040, Rasth."), "GG25")


@pytest.mark.parametrize("text", ["", "irgendwann", "KW 60", "31.02.",
                                  "Ende Smarch"])
def test_date_garbage_unparsed(text):
    unparsed(normalize_date(text, REF))


# ------------------------------------------------------------------ Medium

@pytest.mark.parametrize("text,canon", [
    ("Trinkwasser", "trinkwasser"), ("TW", "trinkwasser"),
    ("Heizungswasser", "heizungswasser"), ("Heizung", "heizungswasser"),
    ("Sattdampf", "dampf"), ("Druckluft", "druckluft"), ("Erdgas", "gas"),
    ("Heizungsstrang", "heizungswasser"), ("Heizkreis", "heizungswasser"),
    ("für den Heizungsstrang", "heizungswasser"),
    ("im Heizkreis", "heizungswasser"),
    ("Salzsäure 30%", "salzsäure 30%"),  # free text passes through lowered
])
def test_medium(text, canon):
    ok(normalize_medium(text), canon)


# ------------------------------------------------------------------ Grading

def test_key_equality_is_exact_match_after_normalization():
    """The ratified grading rule: different spellings, same key; different
    meanings, different key; ambiguity compares as a set."""
    assert normalize_dn("DN50").key() == normalize_dn("2 Zoll").key()
    assert normalize_dn("DN50").key() != normalize_dn("DN65").key()
    assert (normalize_werkstoff("V4A").key()
            == normalize_werkstoff("v4a").key())
    assert (normalize_werkstoff("V4A").key()
            != normalize_werkstoff("1.4408").key())  # set != member: flagged
    assert (normalize_pn("Class 150").key()
            == normalize_pn("unfug").key() == (UNPARSED,))


def test_canonical_forms_are_fixpoints():
    """Ground-truth labels are written in canonical form and must survive
    normalization unchanged — otherwise grader comparisons are meaningless."""
    for text, fn in [("50", normalize_dn), ("16", normalize_pn),
                     ("1.4408", normalize_werkstoff),
                     ("GGG40", normalize_werkstoff),
                     ("wafer", normalize_anschluss),
                     ("IG", normalize_anschluss)]:
        n = fn(text)
        assert n.status == OK
        assert fn(str(n.value)).value == n.value


def test_dispatcher_routes_and_guards():
    assert normalize("dn", "DN50").value == 50
    assert normalize("werkstoff", "GGG40").value == "GGG40"
    assert normalize("quantity", "20 Stk").value == (Decimal(20), "Stk")
    assert normalize("liefertermin", "KW 32", ref=REF).status == OK
    with pytest.raises(ValueError):
        normalize("liefertermin", "KW 32")  # no reference date


def test_between_flanges_is_wafer_not_flanged():
    from app.normalization import scan_anschluss
    """A valve mounted BETWEEN flanges has none of its own — it is the
    wafer type. Spelled out with a space ("zum Einbau zwischen
    Flanschen", ordinary LV wording) the compound token missed it and
    the generic "flansch" claimed it, so the harvester asked for a
    physically different valve at a different price."""
    for text in ("zum Einbau zwischen Flanschen",
                 "Absperrklappe zum Einbau zwischen Flansche, DN100",
                 "Einbau zwischen zwei Flanschen",
                 "Einbau zwischen den Flanschen",
                 "Zwischenflansch-Ausführung",
                 "Wafer-Typ"):
        assert scan_anschluss(text) == "wafer", text


def test_genuine_flanged_wording_still_reads_flansch():
    from app.normalization import scan_anschluss
    for text in ("Flanschanschluss nach EN 1092",
                 "Flanschkugelhahn DN50",
                 "geflanschte Ausführung"):
        assert scan_anschluss(text) == "flansch", text


# ------------------------------------------------------------ Temperatur

@pytest.mark.parametrize("text,pair", [
    ("bis 120 °C", (None, 120)), ("bis 120°C", (None, 120)),
    ("bis zu 95°C", (None, 95)), ("max. 180 Grad", (None, 180)),
    ("max 90 °C", (None, 90)), ("maximal 90 Grad C", (None, 90)),
    ("Tmax = 120 °C", (None, 120)), ("T-max 120 °C", (None, 120)),
    ("Betriebstemperatur max. 90 °C", (None, 90)),
    ("Betriebstemperatur bis 130 °C", (None, 130)),
    ("-10…+90°C", (-10, 90)), ("-10...+90 °C", (-10, 90)),
    ("-10 °C bis +90 °C", (-10, 90)), ("−10 – 90 °C", (-10, 90)),
    ("Einsatztemperatur -10…+90°C", (-10, 90)),
    ("20-90 °C", (20, 90)),
    ("Heißwasser 130°C", (130, 130)), ("90°C", (90, 90)),
    ("90 °C", (90, 90)), ("90 Grad", (90, 90)), ("90 Celsius", (90, 90)),
    ("120 C", (120, 120)), ("12,5 °C", (12.5, 12.5)), ("90", (90, 90)),
    ("ab 5 °C", (5, None)), ("min. 5 °C", (5, None)),
    ("90/70 °C", (70, 90)),                        # Vorlauf/Rücklauf
    # the DATANORM Merkmal shapes (ARI "max. Temp." / "Temp.-Grenze")
    ("-10 bis +450 Grad C", (-10, 450)), ("- 10 bis + 80 Grad C", (-10, 80)),
    ("200 Grad C", (200, 200)),
    # several statements: the envelope, an open end stays open
    ("max. 90 °C, kurzzeitig 110 °C", (None, 110)),
])
def test_temperatur_parses(text, pair):
    ok(normalize_temperatur(text), pair)


@pytest.mark.parametrize("text", [
    "", "Raumtemperatur", "heiß", "Heißwasser", "90 °F", "300 K",
    "90 bis 20 °C",            # inverted range: never guessed
])
def test_temperatur_unparsed(text):
    unparsed(normalize_temperatur(text))


def test_temperatur_dispatch_and_rendering():
    ok(normalize("temperatur", "max. 90 °C"), (None, 90))
    assert format_temperatur([None, 90]) == "max. 90 °C"
    assert format_temperatur([-10, 90]) == "-10 bis 90 °C"
    assert format_temperatur([130, 130]) == "130 °C"
    assert format_temperatur([5, None]) == "min. 5 °C"
    assert format_temperatur([12.5, 12.5]) == "12,5 °C"
    for pair in ([None, 90], [-10, 90], [130, 130], [5, None], [12.5, 12.5]):
        assert normalize_temperatur(format_temperatur(pair)).value == \
            tuple(pair)
    assert "temperatur" in PAIR_FIELDS and "liefertermin" in PAIR_FIELDS


def test_medium_sheds_a_verbatim_temperature():
    """'Heißwasser 130°C' in the medium field is still the medium
    Heißwasser — the temperature is its own field (contract v4)."""
    ok(normalize_medium("Heißwasser 130°C"), "heisswasser")
    ok(normalize_medium("Heizungswasser, max. 90 °C"), "heizungswasser")
    ok(normalize_medium("Heißwasser bis 130 °C"), "heisswasser")
    ok(normalize_medium("für Heißwasser"), "heisswasser")
    ok(normalize_medium("Fernwärme Rücklauf"), "fernwärme rücklauf")


# ---------------------------------------------------------- Lieferadresse

@pytest.mark.parametrize("text,parts", [
    ("Baustelle Heizzentrale Nord\nIndustriestraße 14\n4600 Wels\nÖsterreich",
     ("Industriestraße 14", "4600", "Wels", "AT",
      "Baustelle Heizzentrale Nord")),
    ("Brauerei Hofmann KG, Wareneingang Tor 2, Am Hafen 7, D-28197 Bremen",
     ("Am Hafen 7", "28197", "Bremen", "DE",
      "Brauerei Hofmann KG, Wareneingang Tor 2")),
    ("Hauptstr. 5, A-4020 Linz", ("Hauptstr. 5", "4020", "Linz", "AT", None)),
    ("Am Hafen 7 28197 Bremen", ("Am Hafen 7", "28197", "Bremen", None,
                                 None)),
    ("Industriestr. 5, 80331 München, Deutschland, Anlieferung Tor 3",
     ("Industriestr. 5", "80331", "München", "DE", "Anlieferung Tor 3")),
    ("Seestrasse 12a, CH-8002 Zürich", ("Seestrasse 12a", "8002", "Zürich",
                                        "CH", None)),
    ("Gewerbepark 3, 4020 Linz Österreich",
     ("Gewerbepark 3", "4020", "Linz", "AT", None)),
])
def test_address_parses_deterministically(text, parts):
    got = parse_address(text)
    assert got["parsed"] is True
    assert (got["strasse"], got["plz"], got["ort"], got["land"],
            got["zusatz"]) == parts
    assert got["text"] == text                    # verbatim kept


def test_four_digit_plz_never_implies_a_country():
    """AT or CH? Flag-never-guess: only an explicit marker sets land."""
    assert parse_address("Hauptplatz 1, 4020 Linz")["land"] is None


@pytest.mark.parametrize("text", [
    "Lieferung an Baustelle BV Klinikum Nord, Linz",   # no PLZ
    "BV Linz-Süd",
    "Werk 1: 4020 Linz, Werk 2: 4600 Wels",            # two PLZ: which?
    "",
])
def test_address_without_one_clear_plz_stays_verbatim_only(text):
    got = parse_address(text)
    assert got["parsed"] is False
    assert got["plz"] is None and got["strasse"] is None
    assert got["text"] == text
    unparsed(normalize("lieferadresse", text))


def test_address_key_folds_spelling_not_facts():
    a = address_key(parse_address("Industriestraße 14, 4600 Wels, AT"))
    b = address_key(parse_address("Industriestrasse 14, 4600 Wels, AT"))
    c = address_key(parse_address("Industriestr. 14, 4600 Wels, AT"))
    assert a == b == c
    assert a != address_key(parse_address("Industriestraße 16, 4600 Wels"))


# ------------------------------------------ edit text round-trip (review)

def _stored(field, norm):
    """What extraction / edit_spec store for a normalized reading."""
    if norm.status == OK:
        return list(norm.value) if field in PAIR_FIELDS else norm.value
    if norm.status == AMBIGUOUS:
        return sorted(norm.candidates)
    return None


def _readings():
    """Every stored value the normalizers can produce for a chip field
    (dictionary sets exhaustively, dates across shapes and years)."""
    from datetime import timedelta

    from app.normalization import _ANSCHLUSS_SYNONYMS, _MONTHS, _WERKSTOFF_SYNONYMS
    out = [("dn", normalize("dn", t)) for t in ("DN50", "2 Zoll", "1/2\"")]
    out += [("pn", normalize("pn", t)) for t in ("PN16", "2,5", "PN10/16",
                                                 "25/40")]
    out += [("anschluss", normalize("anschluss", t))
            for t in _ANSCHLUSS_SYNONYMS]
    out += [("werkstoff", normalize("werkstoff", t))
            for t in list(_WERKSTOFF_SYNONYMS) + ["1.4404/1.4408",
                                                   "Edelstahl V4A",
                                                   "0.7043", "1.0619"]]
    out += [("medium", normalize("medium", t))
            for t in ("TW", "für Heizungswasser", "Heißwasser 130 °C",
                      "Glykol 30 %")]
    out += [("temperatur", normalize("temperatur", t))
            for t in ("max. 120 °C", "-10 bis 90 °C", "90°C", "ab 5 °C",
                      "12,5 °C")]
    for ref in (REF, date(2026, 12, 20), date(2027, 2, 1)):
        texts = ["sofort", "KW 34", "KW 1", "KW 53/2026", "Ende Februar 2028",
                 "15.09.", "01.10.2026 bis 15.10.2026", "2026-08-17"]
        texts += [f"{part} {month}" for part in ("Anfang", "Mitte", "Ende",
                                                 "")
                  for month in list(_MONTHS)[::3]]
        out += [("liefertermin", normalize_date(t, ref)) for t in texts]
    day = date(2026, 1, 1)
    for n in range(0, 800, 7):             # every weekday, leap Feb 2028
        d = day + timedelta(days=n)
        out.append(("liefertermin", normalize_date(d.isoformat(), REF)))
    return [(f, n) for f, n in out if n.status in (OK, AMBIGUOUS)]


def test_format_spec_reads_back_as_exactly_the_stored_value():
    """normalize(field, format_spec(field, stored)) == stored for every
    reading, whatever the reference date — the review edit field starts
    from this text, and re-submitting it is how a reviewer confirms."""
    from app.normalization import format_spec
    readings = _readings()
    assert len(readings) > 250
    for field, norm in readings:
        stored = _stored(field, norm)
        text = format_spec(field, stored)
        for ref in (REF, date(2030, 6, 30)):
            back = _stored(field, normalize(field, text, ref=ref))
            assert back == stored, (field, norm.raw, stored, text, back)


def test_format_liefertermin_shapes_and_explicit_span():
    from app.normalization import format_liefertermin as fmt
    assert fmt(["2026-08-17", "2026-08-17"]) == "17.08.2026"
    assert fmt(["2026-08-17", "2026-08-23"]) == "KW 34/2026"
    assert fmt(["2026-12-28", "2027-01-03"]) == "KW 53/2026"
    assert fmt(["2027-07-21", "2027-07-31"]) == "Ende Juli 2027"
    assert fmt(["2028-02-21", "2028-02-29"]) == "Ende Februar 2028"
    assert fmt(["2027-03-01", "2027-03-31"]) == "März 2027"
    assert fmt(["2026-08-17", "2026-08-21"]) == "17.08.2026 bis 21.08.2026"
    ok(normalize_date("Lieferung 17.08.2026 bis 21.08.2026", REF),
       ("2026-08-17", "2026-08-21"))
    ok(normalize_date("2026-08-17 bis 2026-08-21", REF),
       ("2026-08-17", "2026-08-21"))
    # nothing is inferred on either end: a year-less or reversed span,
    # or one whose ends are not single days, stays flagged
    for text in ("17.08. bis 21.08.", "21.08.2026 bis 17.08.2026",
                 "17.08.2026 bis 31.02.2026", "KW 34 bis KW 36",
                 "Mitte Juli bis Ende Juli"):
        assert normalize_date(text, REF).status == UNPARSED, text

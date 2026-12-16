"""Matcher semantics pinned: exact-and-unique auto-chooses, ambiguity
resolves only via catalog reality, near-misses NEVER match silently, fuzzy
proposes but never chooses. Plus golden consistency: engine vs the labeled
article numbers across all cases — zero false matches."""

import json
import pathlib

import pytest

from app.matching import (
    ARTICLE_LAYER,
    EXCLUDED_LAYER,
    MatchingRules,
    TemperatureLimit,
    identified_by_article,
    load_matching_rules,
    match_position,
    product_temperature,
)

CASES_DIR = (pathlib.Path(__file__).resolve().parent.parent
             / "evals" / "golden_cases")

# a miniature catalog mirroring seed structure
PRODUCTS = [
    {"id": 1, "article_no": "AK-65-16-14408",
     "name": "Absperrklappe DN65 PN16 Edelstahl",
     "description": "Zwischenflansch-Absperrklappe",
     "product_family": "absperrklappe",
     "attributes": {"dn": 65, "pn": 16, "werkstoff": "1.4408",
                    "anschluss": "wafer"}},
    {"id": 2, "article_no": "AK-65-16-GGG40",
     "name": "Absperrklappe DN65 PN16 Sphäroguss",
     "description": "Zwischenflansch-Absperrklappe",
     "product_family": "absperrklappe",
     "attributes": {"dn": 65, "pn": 16, "werkstoff": "GGG40",
                    "anschluss": "wafer"}},
    {"id": 3, "article_no": "KH-25-40-14408",
     "name": "Kugelhahn DN25 PN40 Edelstahl",
     "description": "2-teiliger Kugelhahn IG/IG",
     "product_family": "kugelhahn",
     "attributes": {"dn": 25, "pn": 40, "werkstoff": "1.4408",
                    "anschluss": "IG"}},
]


def match(specs, family="absperrklappe", free_text=None, uncertain=None,
          products=None, rules=None):
    # rules pinned empty: a local config/matching_rules.json must never
    # change what these tests prove
    return match_position({"line_no": 1, "product_family": family,
                           "specs": specs, "free_text": free_text,
                           "uncertain": uncertain or {}},
                          PRODUCTS if products is None else products,
                          rules or MatchingRules())


def test_exact_unique_match_is_chosen_with_reasoning():
    result = match({"dn": 65, "pn": 16, "werkstoff": "GGG40"})
    assert result.chosen.article_no == "AK-65-16-GGG40"
    assert result.chosen.layer == "attribute"
    assert "dn=65" in result.chosen.reasoning
    assert "werkstoff=GGG40" in result.chosen.reasoning


def test_candidate_set_resolves_via_catalog_reality():
    """V4A-style ambiguity: only one member stocked -> resolved, said so."""
    result = match({"dn": 65, "pn": 16, "werkstoff": ["1.4404", "1.4408"]})
    assert result.chosen.article_no == "AK-65-16-14408"
    assert "einzige Übereinstimmung" in result.chosen.reasoning


def test_open_ambiguity_ranks_but_never_chooses():
    """werkstoff unstated: two products fit -> candidates, human decides."""
    result = match({"dn": 65, "pn": 16})
    assert len(result.candidates) == 2
    assert result.chosen is None
    assert all("Auswahl offen" in c.reasoning for c in result.candidates)


def _staal(pn, article_no="AS-150-2540"):
    return {"id": article_no, "article_no": article_no,
            "name": "Absperrschieber STAAL 40 AKD DN150",
            "description": None, "product_family": "absperrschieber",
            "attributes": {"dn": 150, "pn": pn, "werkstoff": "1.0619"}}


def _match_staal(pn_spec, products):
    return match_position(
        {"line_no": 1, "product_family": "absperrschieber",
         "specs": {"dn": 150, "pn": pn_spec, "werkstoff": "1.0619"}},
        products)


def test_dual_rated_product_matches_scalar_pressure_class():
    """A PN 25/40 valve (pn=[25, 40]) satisfies a PN40 inquiry — exact
    attribute hit, auto-chosen when unique, with the product's real
    rating in the reasoning (never a Python repr)."""
    result = _match_staal(40, [_staal([25, 40])])
    assert result.chosen is not None
    assert "pn=25/40 (erfüllt 40) ✓" in result.chosen.reasoning
    assert "[" not in result.chosen.reasoning


def test_dual_pn_spec_is_conjunctive_never_a_class_downgrade():
    """'PN10/16' names a valve covering BOTH classes; the customer's
    actual flange class is unknown. A single-class or partially-
    overlapping product must NEVER match silently (flag-never-guess) —
    only a product covering every stated class is an exact hit."""
    # PN10-only product: no attribute match, nothing auto-chosen
    result = _match_staal([10, 16], [_staal(10)])
    assert result.chosen is None
    assert all(c.layer != "attribute" for c in result.candidates)
    # partial overlap ([6,10] serves PN10 but not PN16): refused too
    result = _match_staal([10, 16], [_staal([6, 10])])
    assert result.chosen is None
    assert all(c.layer != "attribute" for c in result.candidates)
    # full coverage: exact hit, auto-chosen, honest wording
    result = _match_staal([10, 16], [_staal([10, 16])])
    assert result.chosen is not None
    assert "pn=10/16 (deckt 10/16 ab) ✓" in result.chosen.reasoning
    # disjoint: nothing
    result = _match_staal([10, 16], [_staal([25, 40])])
    assert result.chosen is None
    assert all(c.layer != "attribute" for c in result.candidates)


def test_stated_attribute_differences_are_still_named():
    """A dual-rated product and a scalar sibling both satisfy spec pn=40
    — the open set must name the pn difference (product-side lists broke
    the old 'stated attrs are equal across hits' assumption) and the two
    reasoning strings must differ."""
    result = _match_staal(40, [_staal([25, 40], "AS-DUAL"),
                               _staal(40, "AS-SCALAR")])
    assert result.chosen is None
    r_dual, r_scalar = (c.reasoning for c in result.candidates)
    assert r_dual != r_scalar
    assert "unterscheidet sich: pn=25/40" in r_dual
    assert "unterscheidet sich: pn=40" in r_scalar


def test_open_set_names_discriminating_attribute():
    """Candidates identical in every stated attribute: the reasoning names
    the sub-variant attribute that separates them, with each candidate's
    own value — the reviewer answers a question, not a row comparison."""
    products = [
        {"id": 10, "article_no": "SF-15-6-N",
         "name": "Schmutzfänger DN15 PN6 Normalsieb", "description": None,
         "product_family": "schmutzfaenger",
         "attributes": {"dn": 15, "pn": 6, "werkstoff": "GG25",
                        "sieb": "Normalsieb"}},
        {"id": 11, "article_no": "SF-15-6-F",
         "name": "Schmutzfänger DN15 PN6 Feinsieb", "description": None,
         "product_family": "schmutzfaenger",
         "attributes": {"dn": 15, "pn": 6, "werkstoff": "GG25",
                        "sieb": "Feinsieb"}},
    ]
    result = match_position(
        {"line_no": 1, "product_family": "schmutzfaenger",
         "specs": {"dn": 15, "pn": 6, "werkstoff": "GG25"}}, products)
    assert result.chosen is None
    assert "unterscheidet sich: sieb=Normalsieb" in result.candidates[0].reasoning
    assert "unterscheidet sich: sieb=Feinsieb" in result.candidates[1].reasoning


def test_near_miss_never_matches_silently():
    """PN63 requested, only PN16/40 stocked: attribute layer refuses;
    fuzzy may propose, but NOTHING is chosen."""
    result = match({"dn": 25, "pn": 63, "werkstoff": "1.4408"},
                   family="kugelhahn", free_text="Kugelhahn DN25 PN63")
    assert result.chosen is None
    assert all(c.layer == "fuzzy" for c in result.candidates)


def test_no_candidates_is_an_honest_empty():
    result = match({"dn": 500, "pn": 16, "werkstoff": "GGG40"},
                   free_text=None)
    assert result.candidates == [] and result.chosen is None


def test_fuzzy_proposes_from_text():
    result = match({}, family="kugelhahn",
                   free_text="2-teiliger Kugelhahn Edelstahl Innengewinde")
    assert result.candidates and result.chosen is None
    assert result.candidates[0].layer == "fuzzy"
    assert "Textähnlichkeit" in result.candidates[0].reasoning


def test_golden_consistency_zero_false_matches():
    """Engine vs labeled article numbers over every golden position, using
    the real seed catalog structure."""
    from scripts.seed import DN_SIZES, MATERIALS, PN_CLASSES

    products, pid = [], 0
    for dn in DN_SIZES:
        for pn in PN_CLASSES:
            for wnr in MATERIALS:
                pid += 1
                products.append({
                    "id": pid, "article_no": f"AK-{dn}-{pn}-{wnr.replace('.', '')}",
                    "name": f"Absperrklappe DN{dn} PN{pn}",
                    "description": "", "product_family": "absperrklappe",
                    # t_max_c mirrors the seed rows: the v4 goldens state
                    # temperatures, and the T-max check is part of the exam
                    "attributes": {"dn": dn, "pn": pn, "werkstoff": wnr,
                                   "anschluss": "wafer", "t_max_c": 120}})
    for dn in [15, 20, 25, 32]:
        pid += 1
        products.append({
            "id": pid, "article_no": f"KH-{dn}-40-14408",
            "name": f"Kugelhahn DN{dn} PN40", "description": "",
            "product_family": "kugelhahn",
            "attributes": {"dn": dn, "pn": 40, "werkstoff": "1.4408",
                           "anschluss": "IG"}})

    false_matches = []
    for case_dir in sorted(p for p in CASES_DIR.iterdir() if p.is_dir()):
        truth = json.loads(
            (case_dir / "case.json").read_text("utf-8"))["ground_truth"]
        for pos in truth.get("positions", []):
            result = match_position(
                {"line_no": pos["line_no"],
                 "product_family": truth.get("family"),
                 "specs": pos.get("specs", {}), "free_text": None}, products,
                MatchingRules())
            got = result.chosen.article_no if result.chosen else None
            want = pos.get("match_article_no")
            assert got == want, (case_dir.name, pos["line_no"], got, want)
            if got is not None and got != want:
                false_matches.append(case_dir.name)
    assert not false_matches


def test_exclusive_anschluss_set_never_auto_chooses():
    """'Gewinde' normalizes to {IG, AG} — two mutually exclusive
    connections, exactly one of which fits the customer's pipe, and the
    mail never said which. Unlike a werkstoff set (V4A IS 1.4404 or
    1.4408, either genuinely satisfies the term), stock cannot settle
    this: resolving it by catalog reality auto-chose a male-threaded
    valve for a customer who may need female."""
    result = match({"dn": 25, "pn": 40, "werkstoff": "1.4408",
                    "anschluss": ["AG", "IG"]}, family="kugelhahn")
    assert result.chosen is None
    attribute = [c for c in result.candidates if c.layer == "attribute"]
    assert len(attribute) == 1                      # still shortlisted
    assert "Variante unbestätigt" in attribute[0].reasoning
    assert "einzige Übereinstimmung" not in attribute[0].reasoning


def test_unambiguous_anschluss_still_auto_chooses():
    result = match({"dn": 25, "pn": 40, "werkstoff": "1.4408",
                    "anschluss": "IG"}, family="kugelhahn")
    assert result.chosen is not None
    assert result.chosen.article_no == "KH-25-40-14408"


def test_werkstoff_equivalence_set_still_resolves_by_catalog_reality():
    """Ratified 2026-07-22 — must survive the anschluss change."""
    result = match({"dn": 65, "pn": 16, "werkstoff": ["1.4404", "1.4408"]})
    assert result.chosen is not None
    assert result.chosen.article_no == "AK-65-16-14408"
    assert "einzige Übereinstimmung im Sortiment" in result.chosen.reasoning


def test_open_set_note_is_grammatical_german():
    single = match({"dn": 25, "pn": 40, "werkstoff": "1.4408",
                    "anschluss": ["AG", "IG"]}, family="kugelhahn")
    attribute = [c for c in single.candidates if c.layer == "attribute"]
    assert "1 Kandidat —" in attribute[0].reasoning
    assert "1 Kandidaten" not in attribute[0].reasoning


# ------------------------------------------------ X3: uncertain readings

def test_uncertain_attribute_never_carries_an_auto_choice():
    """A unique exact hit on a werkstoff read at 0.62 is exactly the
    silent-wrong-product this system forbids: it becomes an open set
    whose creation-time reason names the field and its confidence."""
    result = match({"dn": 65, "pn": 16, "werkstoff": "GGG40"},
                   uncertain={"werkstoff": 0.62})
    assert result.chosen is None
    (only,) = result.candidates
    assert only.article_no == "AK-65-16-GGG40"
    assert ("Auswahl offen — unsicher erkannt: werkstoff (0,62)"
            in only.reasoning)


def test_uncertain_reading_without_confidence_is_named_too():
    result = match({"dn": 65, "pn": 16, "werkstoff": "GGG40"},
                   uncertain={"dn": None})
    assert result.chosen is None
    assert "dn (ohne Konfidenz)" in result.candidates[0].reasoning


def test_uncertain_non_matching_field_does_not_block():
    """A low-confidence medium or date carries no product choice."""
    result = match({"dn": 65, "pn": 16, "werkstoff": "GGG40",
                    "medium": "kuehlwasser"},
                   uncertain={"medium": 0.5})
    assert result.chosen is not None
    assert "unsicher" not in result.chosen.reasoning


def test_confirmed_value_auto_chooses_again():
    """The reviewer's correction removes the flag (review.edit_spec);
    the same spec without it is an ordinary unique hit."""
    assert match({"dn": 65, "pn": 16, "werkstoff": "GGG40"},
                 uncertain={}).chosen is not None


def test_harvested_positions_without_confidence_are_unaffected():
    """Tender LV positions carry no 'uncertain' key at all."""
    result = match_position(
        {"line_no": 1, "product_family": "absperrklappe",
         "specs": {"dn": 65, "pn": 16, "werkstoff": "GGG40"}},
        PRODUCTS, MatchingRules())
    assert result.chosen is not None


# ------------------------------------------------ X4: article numbers

def _art(pid, article_no, family, **attrs):
    return {"id": pid, "article_no": article_no,
            "name": f"{family} {article_no}", "description": None,
            "product_family": family, "attributes": attrs}


ART_PRODUCTS = [
    _art(21, "4711234567", "kugelhahn", dn=25, pn=40, werkstoff="1.4408",
         anschluss="IG"),
    _art(22, "4711234568", "kugelhahn", dn=32, pn=40, werkstoff="1.4408",
         anschluss="IG"),
    _art(23, "12.046 250", "absperrklappe", dn=50, pn=16, werkstoff="GGG40",
         anschluss="wafer"),
    _art(24, "AK-100-16-GGG40", "absperrklappe", dn=100, pn=16,
         werkstoff="GGG40", anschluss="wafer", t_max_c=120),
    # traps: numbers that texts are full of
    _art(25, "15092026", "absperrklappe", dn=80, pn=16, werkstoff="GGG40"),
    _art(26, "20161000", "absperrklappe", dn=80, pn=10, werkstoff="GGG40"),
    _art(27, "4712", "kugelhahn", dn=15, pn=40, werkstoff="1.4408"),
]


def art_match(specs, free_text, family="kugelhahn", **kw):
    return match(specs, family=family, free_text=free_text,
                 products=ART_PRODUCTS, **kw)


def test_exact_article_number_auto_chooses_with_reasoning():
    result = art_match({"dn": 25}, "Kugelhahn, Art.-Nr. 4711234567")
    assert result.chosen.article_no == "4711234567"
    assert result.chosen.layer == ARTICLE_LAYER
    assert "Artikelnummer 4711234567 exakt ✓" in result.chosen.reasoning
    assert "dn=25 ✓" in result.chosen.reasoning
    assert len(result.candidates) == 1


@pytest.mark.parametrize("written", [
    "4711-234-567", "4711.234.567", "4711/234567",
    "Art.-Nr. 4711 234 567", "Art. Nr. 4711 234567",
])
def test_article_number_separators_fold(written):
    result = art_match({}, f"Kugelhahn {written}")
    assert result.chosen is not None
    assert result.chosen.article_no == "4711234567"


def test_catalog_spacing_reproduced_matches_anywhere():
    result = art_match({"dn": 50}, "Absperrklappe Typ 12.046 250",
                       family="absperrklappe")
    assert result.chosen.article_no == "12.046 250"


def test_article_number_contradicting_a_stated_attribute_stays_open():
    """The customer's number names DN25, their text says DN32: two
    statements disagree, the human decides. The attribute layer's unique
    DN32 hit must NOT auto-choose past the conflict either."""
    result = art_match({"dn": 32, "pn": 40, "werkstoff": "1.4408",
                        "anschluss": "IG"},
                       "Kugelhahn DN32 PN40 1.4408 IG Art.-Nr. 4711234567")
    assert result.chosen is None
    first, second = result.candidates[:2]
    assert first.article_no == "4711234567" and first.layer == ARTICLE_LAYER
    assert "passt nicht zu DN 32 (Artikel: DN 25)" in first.reasoning
    assert second.article_no == "4711234568"
    assert "Artikelnummer im Text weicht ab — Auswahl offen" \
        in second.reasoning


def test_near_miss_is_proposed_never_chosen():
    """A transposition of a real number: 'Tippfehler?' proposal, never
    the choice."""
    result = art_match({}, "Kugelhahn Art.-Nr. 4711243567")
    assert result.chosen is None
    near = [c for c in result.candidates if c.layer == ARTICLE_LAYER]
    assert [c.article_no for c in near] == ["4711234567"]
    assert ("Artikelnummer ähnlich: „4711243567“ ↔ 4711234567 "
            "(Tippfehler?)") in near[0].reasoning


def test_near_miss_to_the_attribute_choice_confirms_it():
    result = art_match({"dn": 25, "pn": 40, "werkstoff": "1.4408",
                        "anschluss": "IG"}, "Kugelhahn Nr. 4711243567")
    assert result.chosen.article_no == "4711234567"
    assert result.chosen.layer == "attribute"


def test_near_miss_to_another_product_opens_the_attribute_choice():
    """The text holds a number one transposition from the DN25 article
    while the specs say DN32: conflicting evidence, so the DN32 hit stays
    open and the near-miss is shown with its contradiction named."""
    result = art_match({"dn": 32, "pn": 40, "werkstoff": "1.4408",
                        "anschluss": "IG"}, "Kugelhahn Nr. 4711243567")
    assert result.chosen is None
    first, near = result.candidates
    assert first.article_no == "4711234568"
    assert "Artikelnummer ähnlich zu anderem Artikel" in first.reasoning
    assert near.layer == ARTICLE_LAYER
    assert "passt nicht zu DN 32 (Artikel: DN 25)" in near.reasoning


def test_near_miss_between_dense_neighbours_identifies_nothing():
    """4711234560 is one edit from BOTH 4711234567 and 4711234568 —
    sequential catalogs make that common; it is not proposed."""
    result = art_match({}, "Kugelhahn 4711234560")
    assert not [c for c in result.candidates if c.layer == ARTICLE_LAYER]


@pytest.mark.parametrize("text", [
    "20 Stk Absperrklappe DN80 PN16 GGG40, Lieferung 15.09.2026",
    "Pos | 20 | 16 | 1000 | Absperrklappe",
    "DN 80 PN 16 20161000".replace("20161000", "2016 1000"),
    "Werkstoff 1.4404/1.4408, 4712 Stk, KW 34, 1/2 Zoll",
    "Absperrklappe DN100 PN16 GGG40",
])
def test_article_layer_never_fires_on_dates_dn_pn_or_quantities(text):
    result = art_match({"dn": 80}, text, family="absperrklappe")
    assert not [c for c in result.candidates if c.layer == ARTICLE_LAYER]
    assert result.chosen is None or result.chosen.layer != ARTICLE_LAYER


def test_article_number_hit_excluded_by_temperature_is_listed():
    result = art_match({"temperatur": [None, 130]},
                       "Absperrklappe AK-100-16-GGG40", family="absperrklappe")
    assert result.chosen is None
    excluded = [c for c in result.candidates if c.layer == EXCLUDED_LAYER]
    assert excluded and excluded[0].article_no == "AK-100-16-GGG40"
    assert "T-max 120 °C < 130 °C ✗" in excluded[0].reasoning


@pytest.mark.parametrize("text", [
    "Art.-Nr. 4711234567, 2 Stück",
    "Art.-Nr. 4711234567 2 Stk",
    "Art.-Nr. 4711234567 (2 Stück)",
    "Art.-Nr. 4711234567, 1 Stück",
])
def test_a_quantity_after_a_cued_number_is_never_joined_onto_it(text):
    """The real ARI catalog holds 1005000801 AND 10050008012 (88 such
    prefix+digit pairs): 'Art.-Nr. 1005000801, 2 Stück' joined the count
    onto the number and ranked the OTHER article first as 'exakt'."""
    products = ART_PRODUCTS + [
        _art(28, "47112345672", "kugelhahn", dn=25, pn=40,
             werkstoff="1.4408", anschluss="AG"),
        _art(29, "47112345671", "kugelhahn", dn=25, pn=40,
             werkstoff="1.4408", anschluss="AG")]
    result = match({}, family="kugelhahn", free_text=text, products=products)
    assert [c.article_no for c in result.candidates] == ["4711234567"]
    assert result.chosen.article_no == "4711234567"
    assert identified_by_article(text, products)["article_no"] \
        == "4711234567"


@pytest.mark.parametrize("text,joined", [
    ("Art.-Nr. 4711 234 567 x 5", True),     # a count AFTER the multiplier
    ("Art.-Nr. 4711 234567, 2 Stk", True),
    ("Art.-Nr. 4711, 234 567", False),       # a comma separates facts
    ("Art.-Nr. 4711234 567 Stück", False),   # 567 pieces, not a group
])
def test_cued_digit_groups_join_only_as_groups_of_one_number(text, joined):
    result = art_match({}, text)
    articles = [c.article_no for c in result.candidates
                if c.layer == ARTICLE_LAYER]
    assert ("4711234567" in articles) is joined


def test_the_written_number_wins_over_a_cued_join():
    products = ART_PRODUCTS + [_art(30, "4711234", "kugelhahn", dn=15,
                                    pn=40, werkstoff="1.4408")]
    result = match({}, family="kugelhahn", free_text="Art.-Nr. 4711234 567",
                   products=products)
    assert [c.article_no for c in result.candidates] == ["4711234"]
    assert result.chosen.article_no == "4711234"


def test_uncertain_reading_never_carries_an_article_choice():
    """'max. 1?0 °C' read as 110 at 0.40: the article's T-max 120 'passing'
    it proves nothing — the true value may be 170. The choice stays open
    and names the field, like the attribute layer."""
    result = art_match({"temperatur": [None, 110]},
                       "2 Stk Art.-Nr. AK-100-16-GGG40 max. 1?0 °C",
                       family="absperrklappe",
                       uncertain={"temperatur": 0.4})
    assert result.chosen is None
    first = result.candidates[0]
    assert first.article_no == "AK-100-16-GGG40"
    assert first.layer == ARTICLE_LAYER
    assert "unsicher erkannt: temperatur (0,40)" in first.reasoning

    agreeing = art_match({"dn": 25}, "Kugelhahn, Art.-Nr. 4711234567",
                         uncertain={"dn": 0.3})
    assert agreeing.chosen is None
    assert "unsicher erkannt: dn (0,30)" in agreeing.candidates[0].reasoning
    # an uncertain field the matcher does not compare changes nothing
    assert art_match({"dn": 25, "medium": "wasser"},
                     "Kugelhahn, Art.-Nr. 4711234567",
                     uncertain={"medium": 0.3}).chosen is not None


def test_article_number_hit_with_unknown_t_max_is_not_chosen():
    result = art_match({"temperatur": [None, 90]},
                       "Kugelhahn Art.-Nr. 4711234567")
    assert result.chosen is None
    assert "T-max nicht im Katalog — prüfen" in result.candidates[0].reasoning


# ------------------------------------------------ X5: temperature

AK_T = [
    _art(31, "AK-T-120", "absperrklappe", dn=80, pn=16, werkstoff="GGG40",
         anschluss="wafer", t_max_c=120),
    _art(32, "AK-T-450", "absperrklappe", dn=80, pn=16, werkstoff="1.4408",
         anschluss="wafer", max_temp="-10 bis +450 Grad C"),
]


def test_t_max_reasoning_on_auto_choice():
    result = match({"dn": 80, "pn": 16, "werkstoff": "GGG40",
                    "temperatur": [None, 90]}, products=AK_T)
    assert result.chosen.article_no == "AK-T-120"
    assert "T-max 120 °C ≥ 90 °C ✓" in result.chosen.reasoning


def test_too_hot_product_is_excluded_and_listed_never_dropped():
    result = match({"dn": 80, "pn": 16, "werkstoff": "GGG40",
                    "temperatur": [None, 130]}, products=AK_T)
    assert result.chosen is None
    (only,) = result.candidates
    assert only.layer == EXCLUDED_LAYER and only.score == 0.0
    assert only.reasoning.startswith("ausgeschlossen: T-max 120 °C < 130 °C")


def test_excluded_exact_hit_is_the_answer_no_fuzzy_noise():
    """The exact product exists but is not rated for 130 °C: that IS the
    answer. Fuzzy proposals of other sizes (also unrated) must not bury
    it — the old 'first layer with candidates wins' holds for excluded
    hits too."""
    products = AK_T + [_art(33, "AK-T-100", "absperrklappe", dn=100, pn=16,
                            werkstoff="GGG40", anschluss="wafer",
                            t_max_c=120)]
    for p in products:
        p["name"] = f"Absperrklappe DN{p['attributes']['dn']} PN16"
    result = match({"dn": 80, "pn": 16, "werkstoff": "GGG40",
                    "temperatur": [None, 130]}, products=products,
                   free_text="Absperrklappe DN80 PN16 GGG40 Heißwasser")
    assert [c.article_no for c in result.candidates] == ["AK-T-120"]
    assert result.candidates[0].layer == EXCLUDED_LAYER


def test_exclusion_narrows_an_open_set_to_the_rated_product():
    """werkstoff unstated core -> never auto; the hotter-rated member
    stays proposable, the other is listed as excluded AFTER it."""
    result = match({"dn": 80, "pn": 16, "temperatur": [130, 130]},
                   products=AK_T)
    assert result.chosen is None
    assert [c.layer for c in result.candidates] == ["attribute",
                                                    EXCLUDED_LAYER]
    assert result.candidates[0].article_no == "AK-T-450"
    assert "T-max 450 °C ≥ 130 °C ✓" in result.candidates[0].reasoning


def test_t_min_below_the_product_range_excludes():
    result = match({"dn": 80, "pn": 16, "werkstoff": "1.4408",
                    "temperatur": [-20, 90]}, products=AK_T)
    assert result.chosen is None
    assert "T-min -10 °C > -20 °C ✗" in result.candidates[0].reasoning


def test_unknown_t_max_blocks_auto_choice():
    result = match({"dn": 65, "pn": 16, "werkstoff": "GGG40",
                    "temperatur": [90, 90]})
    assert result.chosen is None
    assert "T-max nicht im Katalog — prüfen" in result.candidates[0].reasoning


def test_no_stated_temperature_changes_nothing():
    result = match({"dn": 80, "pn": 16, "werkstoff": "GGG40"}, products=AK_T)
    assert result.chosen.article_no == "AK-T-120"
    assert "T-max" not in result.chosen.reasoning


# zero false matches for ONE-SIDED temperatures: 'ab 130 °C' normalizes
# to (130, None), 'bis -40 °C' to (None, -40). Only the stated end used
# to be compared with its own limit — a 120 °C valve auto-chose for
# 'Dampf ab 130 °C' with no temperature text at all.

def test_lower_bound_above_t_max_excludes():
    result = match({"dn": 80, "pn": 16, "werkstoff": "GGG40",
                    "temperatur": [130, None]}, products=AK_T)
    assert result.chosen is None
    (only,) = result.candidates
    assert only.layer == EXCLUDED_LAYER
    assert "T-max 120 °C < 130 °C ✗" in only.reasoning


def test_lower_bound_with_unknown_t_max_is_not_chosen():
    result = match({"dn": 65, "pn": 16, "werkstoff": "GGG40",
                    "temperatur": [130, None]})
    assert result.chosen is None
    assert "T-max nicht im Katalog — prüfen" in result.candidates[0].reasoning


def test_upper_bound_below_t_min_excludes():
    result = match({"dn": 80, "pn": 16, "werkstoff": "1.4408",
                    "temperatur": [None, -40]}, products=AK_T)
    assert result.chosen is None
    (only,) = result.candidates
    assert only.layer == EXCLUDED_LAYER
    assert "T-min -10 °C > -40 °C ✗" in only.reasoning


def test_one_sided_temperature_within_both_limits_still_chooses():
    result = match({"dn": 80, "pn": 16, "werkstoff": "1.4408",
                    "temperatur": [200, None]}, products=AK_T)
    assert result.chosen.article_no == "AK-T-450"
    assert "T-max 450 °C ≥ 200 °C ✓" in result.chosen.reasoning


def test_one_sided_temperature_excludes_an_article_number_hit():
    result = art_match({"temperatur": [130, None]},
                       "Absperrklappe AK-100-16-GGG40", family="absperrklappe")
    assert result.chosen is None
    excluded = [c for c in result.candidates if c.layer == EXCLUDED_LAYER]
    assert [c.article_no for c in excluded] == ["AK-100-16-GGG40"]
    assert "T-max 120 °C < 130 °C ✗" in excluded[0].reasoning


@pytest.mark.parametrize("attrs,hi,lo", [
    ({"t_max_c": 120}, 120, None),
    ({"max_temp": "200 Grad C"}, 200, None),
    ({"max_temp": "-10 bis +450 Grad C"}, 450, -10),
    ({"einsatz_von": "- 10 bis + 80 Grad C"}, 80, -10),
    ({"einsatz_von": "Wasser, Glykol"}, None, None),     # not a temperature
    ({"max_temp": "-10 bis +450 Grad C",
      "einsatz_von": "-10 bis +300 Grad C"}, 300, -10),  # strictest binds
    # ARI 'Temp.-Grenze' / 'Temp.Grenze' / 'Mediumtemperatur' Merkmale
    ({"temp_grenze": "- 10 bis + 130 Grad C"}, 130, -10),
    ({"temp_grenze": "-10 bis 80 Grad C"}, 80, -10),
    ({"temp_grenze": "130 Grad C"}, 130, None),         # single = maximum
    ({"temp_grenze": "siehe Datenblatt"}, None, None),  # no unit, no limit
    ({"medium_temp": "-10 bis + 350 Grad C"}, 350, -10),
    ({"max_temp": "-10 bis +450 Grad C",
      "temp_grenze": "- 10 bis + 130 Grad C"}, 130, -10),
    ({}, None, None),
])
def test_product_temperature_from_real_datanorm_shapes(attrs, hi, lo):
    limits = product_temperature(_art(1, "X", "absperrventil", **attrs),
                                 MatchingRules())
    assert (limits["hi"], limits["lo"]) == (hi, lo)


MESSING = MatchingRules(temperature_limits=(TemperatureLimit(
    name="Messing-Kugelhähne max. 110 °C",
    when={"product_family": "kugelhahn", "werkstoff": "CW617N"},
    max_c=110),))
KH_MS = [_art(41, "KH-MS-25", "kugelhahn", dn=25, pn=40, werkstoff="CW617N",
              anschluss="IG"),
         _art(42, "KH-MS-25-T", "kugelhahn", dn=25, pn=40,
              werkstoff="CW617N", anschluss="AG", t_max_c=150)]


def test_configured_rule_supplies_t_max_with_its_name():
    result = match({"dn": 25, "pn": 40, "werkstoff": "CW617N",
                    "anschluss": "IG", "temperatur": [None, 90]},
                   family="kugelhahn", products=KH_MS, rules=MESSING)
    assert result.chosen.article_no == "KH-MS-25"
    assert ("T-max 110 °C ≥ 90 °C ✓ (Regel „Messing-Kugelhähne max. "
            "110 °C“)") in result.chosen.reasoning


def test_configured_rule_excludes_and_tightens_the_catalog():
    """The catalog says 150 °C, the rule 110 °C: the stricter binds."""
    result = match({"dn": 25, "pn": 40, "werkstoff": "CW617N",
                    "anschluss": "AG", "temperatur": [None, 120]},
                   family="kugelhahn", products=KH_MS, rules=MESSING)
    assert result.chosen is None
    (only,) = result.candidates
    assert only.layer == EXCLUDED_LAYER
    assert "T-max 110 °C < 120 °C ✗ (Regel" in only.reasoning


def test_rule_never_claims_a_product_with_unknown_attributes():
    product = _art(43, "KH-X", "kugelhahn", dn=25, pn=40)   # werkstoff ?
    limits = product_temperature(product, MESSING)
    assert limits["hi"] is None


def test_rules_file_absent_is_empty_and_example_is_valid(tmp_path):
    assert load_matching_rules(tmp_path / "missing.json") == MatchingRules()
    example = (pathlib.Path(__file__).resolve().parent.parent / "config"
               / "matching_rules.example.json")
    rules = load_matching_rules(example)
    assert rules.temperature_limits == ()          # empty by default


def test_rules_file_typos_fail_loud(tmp_path):
    """A rule that silently never applies would quote a product outside
    its rating: unknown keys and limit-less rules are refused."""
    bad = tmp_path / "rules.json"
    bad.write_text(json.dumps({"temperature_limits": [
        {"name": "x", "when": {"werkstoff": "CW617N"}, "maxc": 110}]}),
        encoding="utf-8")
    with pytest.raises(Exception):
        load_matching_rules(bad)
    bad.write_text(json.dumps({"temperatur_limits": []}), encoding="utf-8")
    with pytest.raises(Exception):
        load_matching_rules(bad)
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"_doc": "comment", "temperature_limits": [
        {"name": "Messing", "when": {"werkstoff": "CW617N"}, "max_c": 110}]}),
        encoding="utf-8")
    assert load_matching_rules(good).temperature_limits[0].max_c == 110

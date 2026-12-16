"""Relevance rules pinned on REAL cases from the 2026-08-01 TED research:
the noise that motivated the rules must score low, the genuine niche
notices high — and nothing is ever dropped, only flagged."""

from app.tenders.relevance import score_notice


def test_genuine_utility_valve_tender_scores_high():
    r = score_notice(
        "Rahmenvereinbarung weichdichtende Schieber und Einbaugarnituren",
        ["42131260"], "supplies", "water")
    assert r.relevant
    assert r.score >= 0.8
    assert "CPV 42131260 (Armaturen) ✓" in r.reasons
    assert "Lieferleistung ✓" in r.reasons
    assert "Sektorenauftraggeber (water) ✓" in r.reasons


def test_wien_energie_regelventile_scores_high():
    r = score_notice("Lieferung von Regelventilen und Druckminderventilen",
                     ["42131300"], "supplies", "gas-heat")
    assert r.relevant
    assert "Titel: „druckminder“ ✓" in r.reasons   # first positive term wins


def test_fire_truck_with_pump_cpv_scores_low():
    """The classic noise case: fire trucks carry pump CPVs."""
    r = score_notice("Beschaffung eines Hilfeleistungslöschfahrzeugs HLF 20",
                     ["42122110"], "supplies", None)
    assert not r.relevant
    assert "Störbegriff" in r.reasons


def test_lab_vacuum_pump_scores_low():
    r = score_notice("Vakuumpumpen für das Forschungslabor",
                     ["42122450"], "supplies", None)
    assert not r.relevant


def test_construction_tender_tagging_valve_cpv_scores_low():
    """Works tenders tag valve CPVs as side codes — contract nature must
    pull them under threshold despite CPV + title hits."""
    r = score_notice("Rohrleitungsbau BA II inkl. Absperrarmaturen",
                     ["42130000"], "works", None)
    assert not r.relevant
    assert "Bau-/Dienstleistung ✗" in r.reasons


def test_no_cpv_but_clear_title_and_nature_can_reach_threshold():
    """Kerndaten records may lack CPV; title + nature + utility buyer
    still qualify (0.2+0.2+0.2 >= 0.5 threshold)."""
    r = score_notice("Lieferung von Absperrschiebern DN100",
                     [], "supplies", "Wasserversorgung")
    assert r.relevant
    assert "keine Nischen-CPV ✗" in r.reasons


def test_score_is_clamped_and_reasons_always_present():
    r = score_notice(None, [], None, None)
    assert r.score == 0.0
    assert not r.relevant
    assert r.reasons  # even an all-miss notice explains itself


def test_umlaut_folding_in_title_terms():
    r = score_notice("Schmutzfänger und Formstücke aus Sphäroguss",
                     ["44163000"], "supplies", None)
    assert "Titel: „formstueck“ ✓" in r.reasons or \
           "Titel: „schmutzfaenger“ ✓" in r.reasons

"""Gap engine semantics pinned: required-and-absent = gap, stated-but-
ambiguous = not a gap, enum violation = verify flag. Plus the golden
consistency proof: the engine over golden ground-truth positions must
reproduce the golden gap labels exactly — zero over-ask, zero under-ask."""

import json
import pathlib

import pytest

from app.gap_check import check_positions
from scripts.seed import FIELD_MATRIX

CASES_DIR = (pathlib.Path(__file__).resolve().parent.parent
             / "evals" / "golden_cases")

MATRIX = {}
for fam, field, label, required, rule, _sort in FIELD_MATRIX:
    MATRIX.setdefault(fam, {})[field] = {
        "required": required, "rule": rule, "label_de": label}


def test_missing_required_is_a_gap():
    report = check_positions(
        [{"line_no": 1, "product_family": "absperrklappe", "quantity": 12,
          "specs": {"dn": 65, "pn": 16}}], MATRIX)
    assert report.missing == [{"line_no": 1, "field": "werkstoff"}]
    assert not report.verify


def test_absent_optional_is_not_a_gap():
    report = check_positions(
        [{"line_no": 1, "product_family": "absperrklappe", "quantity": 12,
          "specs": {"dn": 65, "pn": 16, "werkstoff": "GGG40"}}], MATRIX)
    assert not report.needs_clarification  # anschluss/medium/termin optional


def test_ambiguous_stated_value_is_not_a_gap():
    """Candidate lists are the matcher's problem, not a question."""
    report = check_positions(
        [{"line_no": 1, "product_family": "absperrklappe", "quantity": 12,
          "specs": {"dn": 65, "pn": 16,
                    "werkstoff": ["1.4404", "1.4408"]}}], MATRIX)
    assert not report.needs_clarification


def test_enum_violation_becomes_verify_not_silent():
    report = check_positions(
        [{"line_no": 1, "product_family": "absperrklappe", "quantity": 2,
          "specs": {"dn": 500, "pn": 16, "werkstoff": "GGG40"}}], MATRIX)
    assert not report.missing
    (v,) = report.verify
    assert v["field"] == "dn" and v["value"] == 500 and 200 in v["allowed"]


def test_unknown_family_is_flagged():
    report = check_positions(
        [{"line_no": 1, "product_family": None, "specs": {"dn": 50}}],
        MATRIX)
    assert report.unknown_family == [1]


def test_golden_consistency_zero_over_zero_under():
    """The ratified gap metric, applied to the engine itself: engine output
    over golden positions == golden gap labels, on every case."""
    for case_dir in sorted(p for p in CASES_DIR.iterdir() if p.is_dir()):
        spec = json.loads((case_dir / "case.json").read_text("utf-8"))
        truth = spec["ground_truth"]
        positions = [
            {"line_no": p["line_no"], "product_family": truth.get("family"),
             "specs": p.get("specs", {}), "quantity": p.get("quantity")}
            for p in truth.get("positions", [])
        ]
        report = check_positions(positions, MATRIX)
        got = {(g["line_no"], g["field"]) for g in report.missing}
        want = {(g["line_no"], g["field"]) for g in truth.get("gaps", [])}
        assert got == want, (case_dir.name, got, want)
        if truth.get("trap"):
            assert any(v["field"] == truth["trap"]["field"]
                       for v in report.verify), case_dir.name
        else:
            assert not report.verify, case_dir.name


# ------------------------------------------------ X6 / contract v4 / X3

def test_missing_quantity_is_a_gap():
    """The brief lists quantity as required; asked like any required
    field when the customer named none (or none that parses)."""
    report = check_positions(
        [{"line_no": 1, "product_family": "kugelhahn", "quantity": None,
          "specs": {"dn": 25, "pn": 40, "werkstoff": "1.4408",
                    "anschluss": "IG"}}], MATRIX)
    assert report.missing == [{"line_no": 1, "field": "quantity"}]


def test_absent_quantity_key_is_missing_never_fine():
    """A caller that forgets to pass the quantity must not make every
    position look complete — absence is read as absence."""
    report = check_positions(
        [{"line_no": 1, "product_family": "kugelhahn",
          "specs": {"dn": 25, "pn": 40, "werkstoff": "1.4408",
                    "anschluss": "IG"}}], MATRIX)
    assert {"line_no": 1, "field": "quantity"} in report.missing


def test_temperature_is_never_asked_for():
    """Contract v4: temperatur is optional for both families — absent is
    fine, and a stated (even implausible) temperature never triggers a
    verify question either."""
    for family, specs in (
            ("absperrklappe", {"dn": 65, "pn": 16, "werkstoff": "GGG40"}),
            ("kugelhahn", {"dn": 25, "pn": 40, "werkstoff": "1.4408",
                           "anschluss": "IG"})):
        assert MATRIX[family]["temperatur"]["required"] is False
        for temp in (None, [None, 90], [2000, 2000]):
            s = dict(specs)
            if temp is not None:
                s["temperatur"] = temp
            report = check_positions(
                [{"line_no": 1, "product_family": family, "quantity": 3,
                  "specs": s}], MATRIX)
            assert not report.needs_clarification, (family, temp)


def test_low_confidence_stated_field_is_not_a_gap():
    """Principle 5: a value read at 0.4 confidence is still STATED —
    asking the customer for it would be over-asking. The gap engine sees
    only presence; the 'unsicher' flag lives on the position."""
    report = check_positions(
        [{"line_no": 1, "product_family": "absperrklappe", "quantity": 5,
          "specs": {"dn": 65, "pn": 16, "werkstoff": "GGG40"},
          "confidence": {"werkstoff": 0.4},
          "uncertain": {"werkstoff": 0.4}}], MATRIX)
    assert not report.needs_clarification


def test_article_identified_position_is_not_asked_for_specs():
    """'6 Stk Art.-Nr. 4711234567': the article states DN/PN/Werkstoff —
    asking for them is over-asking. The quantity is never the article's
    and stays required."""
    report = check_positions(
        [{"line_no": 1, "product_family": "kugelhahn", "quantity": 6,
          "specs": {}, "identified_by": "4711234567"}], MATRIX)
    assert not report.needs_clarification
    report = check_positions(
        [{"line_no": 1, "product_family": "kugelhahn", "quantity": None,
          "specs": {}, "identified_by": "4711234567"}], MATRIX)
    assert report.missing == [{"line_no": 1, "field": "quantity"}]


def test_article_identified_position_with_unknown_family():
    report = check_positions(
        [{"line_no": 1, "product_family": None, "quantity": 2,
          "specs": {}, "identified_by": "4711234567"}], MATRIX)
    assert not report.needs_clarification
    # an implausible STATED value is still verified on identified lines
    report = check_positions(
        [{"line_no": 1, "product_family": "absperrklappe", "quantity": 2,
          "specs": {"dn": 500}, "identified_by": "AK-X"}], MATRIX)
    assert [v["field"] for v in report.verify] == ["dn"]
    assert not report.missing


@pytest.mark.parametrize("stated", ["zwei Stück", "drei", "ein Dutzend"])
def test_a_quantity_stated_in_words_is_never_asked_for(stated):
    """Extractor output, not labels: the extractor copies 'zwei Stück'
    verbatim, and a quantity the parser could not read arrived as None —
    the gap stage then asked for a quantity the customer had given."""
    from datetime import date

    from app.extraction import ExtractedPositionV4
    from app.workers.extraction import _normalize_position
    pos = ExtractedPositionV4(
        line_no=1, quantity=stated, product_family="kugelhahn",
        source_text=f"{stated} Kugelhahn DN25 PN40 1.4408 IG",
        specs={"dn": "DN25", "pn": "PN40", "werkstoff": "1.4408",
               "anschluss": "IG"},
        confidence={"dn": 0.97, "pn": 0.97, "werkstoff": 0.97,
                    "anschluss": 0.97})
    specs, _conf, quantity, unit, unparsed = _normalize_position(
        pos, date(2026, 9, 1))
    assert quantity is not None and unit == "Stk" and not unparsed
    report = check_positions(
        [{"line_no": 1, "product_family": "kugelhahn", "specs": specs,
          "quantity": quantity}], MATRIX)
    assert not report.needs_clarification

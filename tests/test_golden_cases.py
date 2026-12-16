"""Meta-tests on the golden cases themselves: label quality is enforced,
not hoped for. If a label can't survive normalization, every grade computed
against it would be garbage."""

import json
import pathlib
from datetime import date
from decimal import Decimal

import pytest

from app.gap_check import COLUMN_FIELDS
from app.normalization import (
    OK,
    PAIR_FIELDS,
    address_key,
    format_temperatur,
    normalize,
    normalize_temperatur,
    parse_address,
)
from scripts.seed import FIELD_MATRIX

CASES_DIR = (pathlib.Path(__file__).resolve().parent.parent
             / "evals" / "golden_cases")
CASE_DIRS = sorted(p for p in CASES_DIR.iterdir() if p.is_dir())
CASES = {p.name: json.loads((p / "case.json").read_text(encoding="utf-8"))
         for p in CASE_DIRS}

FAMILY_FIELDS = {}
REQUIRED_FIELDS = {}
for fam, field, _label, required, _rule, _sort in FIELD_MATRIX:
    FAMILY_FIELDS.setdefault(fam, set()).add(field)
    if required:
        REQUIRED_FIELDS.setdefault(fam, set()).add(field)


def test_composition_matches_plan():
    """Founding 12 per plan + real-world-format extensions (13th: LV/
    Ausschreibung excerpt, added 2026-07-28 from the data research) +
    contract v4 (14th/15th, 2026-09-25: no founding case states a
    temperature or a delivery address, so both fields had nothing to be
    graded on)."""
    kinds = {}
    for spec in CASES.values():
        kinds[spec["input_kind"]] = kinds.get(spec["input_kind"], 0) + 1
    assert len(CASES) == 15
    assert kinds == {"email": 10, "excel": 2, "pdf": 1, "scan": 1, "photo": 1}
    tags = [t for spec in CASES.values() for t in spec["tags"]]
    assert tags.count("gap") == 2
    assert tags.count("reference") == 1
    assert tags.count("trap") == 1
    assert tags.count("lv") == 1
    assert tags.count("temperatur") == 2
    assert tags.count("lieferadresse") == 2
    assert tags.count("signature-address-trap") == 2


def test_contract_v4_fields_are_labeled_everywhere():
    """Absent = absent, but EXPLICITLY: every case states whether it has a
    delivery address (null = none), so an extracted signature address is
    graded as the hallucination it is."""
    for name, spec in CASES.items():
        assert "lieferadresse" in spec["ground_truth"], name
    temps = [p["specs"]["temperatur"] for spec in CASES.values()
             for p in spec["ground_truth"]["positions"]
             if "temperatur" in p["specs"]]
    assert len(temps) >= 3
    addresses = [s["ground_truth"]["lieferadresse"] for s in CASES.values()
                 if s["ground_truth"]["lieferadresse"]]
    assert len(addresses) >= 2


@pytest.mark.parametrize("name", list(CASES))
def test_case_structure(name):
    spec = CASES[name]
    gt = spec["ground_truth"]
    date.fromisoformat(spec["ref_date"])
    assert gt["family"] in FAMILY_FIELDS
    line_nos = [p["line_no"] for p in gt["positions"]]
    assert line_nos == list(range(1, len(line_nos) + 1))
    if gt.get("references_previous"):
        assert gt["positions"] == [], "reference cases are unlabelable"


@pytest.mark.parametrize("name", list(CASES))
def test_labels_survive_normalization(name):
    """Every scalar label must be canonical (normalization is a fixpoint on
    it); every candidate-set member likewise; liefertermin must be a valid
    ISO range; quantity must parse."""
    spec = CASES[name]
    gt = spec["ground_truth"]
    family_fields = FAMILY_FIELDS[gt["family"]]
    for pos in gt["positions"]:
        num, unit = pos["quantity"]
        Decimal(num)
        assert unit in ("Stk", "m", "Paar", "Satz")
        for field, value in pos.get("specs", {}).items():
            assert field in family_fields, f"{field} not in {gt['family']} matrix"
            if field == "liefertermin":
                start, end = (date.fromisoformat(v) for v in value)
                assert start <= end
            elif field in PAIR_FIELDS:
                lo, hi = value
                assert lo is not None or hi is not None
                assert lo is None or hi is None or lo <= hi
                # the pair round-trips through its own German rendering
                n = normalize_temperatur(format_temperatur(value))
                assert n.status == OK and n.value == tuple(value), (name, n)
            elif isinstance(value, list):
                assert len(value) > 1, "single-member list — label the scalar"
                for member in value:
                    n = normalize(field, member)
                    assert n.status == OK and n.value == member, \
                        f"{field} candidate {member!r} is not canonical"
            else:
                n = normalize(field, value)
                assert n.status == OK and n.value == value, \
                    f"{field} label {value!r} is not canonical: {n}"
    address = gt.get("lieferadresse")
    if address is not None:
        # the verbatim text must parse to exactly the labeled parts, and
        # it must BE verbatim (line breaks joined with ', ')
        parsed = parse_address(address["text"])
        assert address_key(parsed) == address_key(address), (name, parsed)
        source = (CASES_DIR / name / "input.txt").read_text(encoding="utf-8")
        flat = ", ".join(line.strip() for line in source.splitlines()
                         if line.strip())
        assert address["text"] in flat, name


@pytest.mark.parametrize("name", list(CASES))
def test_gaps_are_required_absent_fields(name):
    """A gap must point at a REQUIRED field of the family, on an existing
    position, that the specs do NOT contain — by definition."""
    gt = CASES[name]["ground_truth"]
    by_line = {p["line_no"]: p for p in gt["positions"]}
    for gap in gt["gaps"]:
        pos = by_line[gap["line_no"]]
        assert gap["field"] in REQUIRED_FIELDS[gt["family"]]
        if gap["field"] in COLUMN_FIELDS:
            assert pos.get(gap["field"]) is None, \
                "a stated field cannot be a gap"
        else:
            assert gap["field"] not in pos.get("specs", {}), \
                "a stated field cannot be a gap"


def test_every_case_has_extraction_input():
    """Extraction-in-isolation needs text for every case: input.txt for
    emails, parsed.txt otherwise."""
    for case_dir in CASE_DIRS:
        kind = CASES[case_dir.name]["input_kind"]
        expected = "input.txt" if kind == "email" else "parsed.txt"
        assert (case_dir / expected).exists(), f"{case_dir.name}: {expected}"


def test_pending_artifacts_are_flagged():
    pending = [n for n, s in CASES.items() if "artifact-pending" in s["tags"]]
    assert sorted(pending) == ["pdf_scan_fax", "photo_baustelle"]
    for name in pending:
        assert CASES[name].get("artifact_note")


def _db_available():
    try:
        from sqlalchemy import text as _text

        from app.db import engine
        with engine.connect() as connection:
            connection.execute(_text("select 1"))
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _db_available(), reason="no database reachable")
def test_golden_loader_removes_rows_whose_case_is_gone():
    """evals.run grades EVERY golden_case row, and the engine tasks read
    only ground_truth — a renamed or removed case directory left its old
    row behind and silently shifted a committed score's denominator."""
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import GoldenCase
    from scripts.load_golden_cases import load

    session = SessionLocal()
    try:
        session.add(GoldenCase(name="zz_renamed_away_case",
                               input_kind="email", ground_truth={},
                               source_uri="evals/golden_cases/gone",
                               origin="synthetic"))
        session.commit()
    finally:
        session.close()

    load()

    session = SessionLocal()
    try:
        names = set(session.execute(select(GoldenCase.name)).scalars())
        assert "zz_renamed_away_case" not in names
        on_disk = {p.name for p in CASES_DIR.iterdir() if p.is_dir()}
        assert names == on_disk
    finally:
        session.close()

"""Grader semantics, pinned: the ratified grading rules must be enforced by
code, not convention. Plus the harness self-test — ground truth replayed as
prediction must score perfectly on every golden case."""

import json
import pathlib

import pytest

from evals.calibration import global_threshold, report
from evals.grader import (
    aggregate,
    aggregate_gaps,
    grade_extract_case,
    grade_gaps_case,
)

CASES_DIR = (pathlib.Path(__file__).resolve().parent.parent
             / "evals" / "golden_cases")


def load_truths():
    out = {}
    for case_dir in sorted(p for p in CASES_DIR.iterdir() if p.is_dir()):
        spec = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
        gt = dict(spec["ground_truth"])
        gt["ref_date"] = spec["ref_date"]
        out[case_dir.name] = gt
    return out


def golden_prediction(truth):
    return {
        "positions": [
            {"line_no": p["line_no"], "quantity": p.get("quantity"),
             "product_family": truth.get("family"),
             "specs": dict(p.get("specs", {}))}
            for p in truth["positions"]
        ],
        "references_previous": truth.get("references_previous", False),
        "lieferadresse": truth.get("lieferadresse"),
        "gaps": [dict(g) for g in truth.get("gaps", [])],
    }


TRUTH = {
    "ref_date": "2026-07-15",
    "family": "absperrklappe",
    "references_previous": False,
    "positions": [
        {"line_no": 1, "quantity": ["5", "Stk"],
         "specs": {"dn": 100, "pn": 16, "werkstoff": "GGG40",
                   "liefertermin": ["2026-08-24", "2026-08-30"]}},
    ],
    "gaps": [],
}


def pred(specs, quantity="5 Stück", line_no=1):
    return {"positions": [{"line_no": line_no, "quantity": quantity,
                           "specs": specs}],
            "references_previous": False}


def field(result, name):
    return result["fields"][name]


def test_raw_extractor_output_is_normalized_before_comparison():
    """'DN100', '4"', 'GGG 40' and 'bis KW 35' are all correct answers."""
    r = grade_extract_case(pred({
        "dn": "DN100", "pn": "PN 16", "werkstoff": "GGG 40",
        "liefertermin": "bis KW 35",
    }), TRUTH)
    for f in ("dn", "pn", "werkstoff", "liefertermin", "quantity"):
        assert field(r, f)["correct"] == 1, f
    r2 = grade_extract_case(pred({"dn": '4"', "pn": 16, "werkstoff": "GGG40",
                                  "liefertermin": ["2026-08-24", "2026-08-30"]}),
                            TRUTH)
    assert field(r2, "dn")["correct"] == 1


def test_wrong_is_wrong_no_partial_credit():
    r = grade_extract_case(pred({"dn": "DN80", "pn": 16, "werkstoff": "GGG40",
                                 "liefertermin": ["2026-08-24", "2026-08-30"]}),
                           TRUTH)
    assert field(r, "dn") == {"correct": 0, "total": 1, "hallucinated": 0}
    assert field(r, "pn")["correct"] == 1


def test_prediction_lists_are_normalized_and_unwrapped():
    truth = {**TRUTH, "positions": [{
        "line_no": 1, "quantity": ["5", "Stk"],
        "specs": {"werkstoff": "GGG40"}}]}
    # a one-member list is the scalar, not a different answer
    r = grade_extract_case(pred({"werkstoff": ["GGG40"]}), truth)
    assert field(r, "werkstoff")["correct"] == 1
    # raw members inside a candidate list get normalized too
    truth_set = {**TRUTH, "positions": [{
        "line_no": 1, "quantity": ["5", "Stk"],
        "specs": {"werkstoff": ["1.4404", "1.4408"]}}]}
    r2 = grade_extract_case(pred({"werkstoff": ["1,4404", "1.4408"]}),
                            truth_set)
    assert field(r2, "werkstoff")["correct"] == 1
    # a bare ISO date prediction for a one-day range label is correct
    truth_day = {**TRUTH, "positions": [{
        "line_no": 1, "quantity": ["5", "Stk"],
        "specs": {"liefertermin": ["2026-09-15", "2026-09-15"]}}]}
    r3 = grade_extract_case(pred({"liefertermin": "2026-09-15"}), truth_day)
    assert field(r3, "liefertermin")["correct"] == 1


def test_ambiguity_set_vs_member():
    truth = {**TRUTH, "positions": [{
        "line_no": 1, "quantity": ["5", "Stk"],
        "specs": {"werkstoff": ["1.4404", "1.4408"]}}]}
    # extractor preserved the customer's words -> the same candidate set
    ok = grade_extract_case(pred({"werkstoff": "V4A"}), truth)
    assert field(ok, "werkstoff")["correct"] == 1
    # extractor invented precision -> wrong
    bad = grade_extract_case(pred({"werkstoff": "1.4408"}), truth)
    assert field(bad, "werkstoff")["correct"] == 0


def test_dual_pn_label_and_verbatim_prediction_agree():
    """A dual rating labeled as the canonical candidate pair must grade
    the verbatim extractor output ('PN10/16') as correct — int label
    members and the normalizer's key space may not split equal facts."""
    truth = {**TRUTH, "positions": [{
        "line_no": 1, "quantity": ["5", "Stk"],
        "specs": {"pn": [10, 16]}}]}
    verbatim = grade_extract_case(pred({"pn": "PN10/16"}), truth)
    assert field(verbatim, "pn")["correct"] == 1
    listed = grade_extract_case(pred({"pn": ["PN10", "PN16"]}), truth)
    assert field(listed, "pn")["correct"] == 1
    # inventing a single class is wrong
    bad = grade_extract_case(pred({"pn": "PN16"}), truth)
    assert field(bad, "pn")["correct"] == 0


def test_hallucination_is_counted_separately():
    r = grade_extract_case(pred({"dn": 100, "pn": 16, "werkstoff": "GGG40",
                                 "liefertermin": ["2026-08-24", "2026-08-30"],
                                 "anschluss": "wafer"}),  # never stated
                           TRUTH)
    assert field(r, "anschluss") == {"correct": 0, "total": 0,
                                     "hallucinated": 1}
    # hallucinations never inflate accuracy
    agg = aggregate({"case": r})
    assert agg["fields"]["anschluss"]["hallucinated"] == 1


def test_missing_and_hallucinated_positions():
    r = grade_extract_case({"positions": [], "references_previous": False},
                           TRUTH)
    assert r["missing_positions"] == [1]
    assert field(r, "dn")["correct"] == 0 and field(r, "dn")["total"] == 1

    r2 = grade_extract_case(
        {"positions": [
            {"line_no": 1, "quantity": ["5", "Stk"],
             "specs": {"dn": 100, "pn": 16, "werkstoff": "GGG40",
                       "liefertermin": ["2026-08-24", "2026-08-30"]}},
            {"line_no": 2, "quantity": ["3", "Stk"], "specs": {"dn": 50}},
        ], "references_previous": False}, TRUTH)
    assert r2["hallucinated_positions"] == [2]


def test_references_previous_is_graded():
    truth = {"ref_date": "2026-07-15", "references_previous": True,
             "positions": [], "gaps": []}
    ok = grade_extract_case({"positions": [], "references_previous": True},
                            truth)
    assert field(ok, "references_previous")["correct"] == 1
    bad = grade_extract_case({"positions": [], "references_previous": False},
                             truth)
    assert field(bad, "references_previous")["correct"] == 0


def test_gap_metric_penalizes_over_asking():
    truth = {"gaps": [{"line_no": 1, "field": "werkstoff"}]}
    perfect = grade_gaps_case({"gaps": [{"line_no": 1, "field": "werkstoff"}]},
                              truth)
    assert perfect["asked_correct"] == 1 and not perfect["over_asked"]

    over = grade_gaps_case({"gaps": [{"line_no": 1, "field": "werkstoff"},
                                     {"line_no": 1, "field": "dn"}]}, truth)
    assert over["over_asked"] == [(1, "dn")]
    agg = aggregate_gaps({"c": over})
    assert agg["gap_accuracy"] == 0.5  # 1 right of (1 expected + 1 over-ask)

    under = grade_gaps_case({"gaps": []}, truth)
    assert under["under_asked"] == [(1, "werkstoff")]


def test_replay_golden_scores_perfect_on_all_real_cases():
    """The harness self-test: ground truth as prediction = 100%, zero
    hallucinations, zero position errors, perfect gap score — on every
    actual golden case."""
    truths = load_truths()
    assert len(truths) == 15
    results, gap_results = {}, {}
    for name, truth in truths.items():
        p = golden_prediction(truth)
        results[name] = grade_extract_case(p, truth)
        gap_results[name] = grade_gaps_case(p, truth)
    agg = aggregate(results)
    assert agg["overall"]["accuracy"] == 1.0
    assert agg["positions"] == {"missing": 0, "hallucinated": 0}
    assert all(t["hallucinated"] == 0 for t in agg["fields"].values())
    gagg = aggregate_gaps(gap_results)
    assert gagg["gap_accuracy"] == 1.0 and gagg["under_asked"] == 0


def test_calibration_bucketing_and_threshold():
    def rec(conf, correct):
        return {"case": "c", "line_no": 1, "field": "dn",
                "confidence": conf, "correct": correct}
    # honest high confidence + junk low confidence: the LOWEST threshold
    # whose accepted set meets the target wins (flag as little as possible)
    # — 0.6 already excludes the 50%-accurate 0.55 band.
    records = ([rec(0.95, True)] * 19 + [rec(0.95, False)]
               + [rec(0.55, True)] * 5 + [rec(0.55, False)] * 5)
    assert global_threshold(records) == 0.6

    per_case = {"c": {"details": records}}
    rep = report(per_case)
    assert rep["records"] == 30
    assert rep["mode"] == "global"           # <50 instances for dn
    hi = next(b for b in rep["buckets"] if b["bucket"] == "[0.9, 1.0]")
    assert hi["n"] == 20 and hi["accuracy"] == 0.95


def test_calibration_handles_no_confidences():
    rep = report({"c": {"details": [{"field": "dn", "correct": True,
                                     "confidence": None}]}})
    assert rep == {"records": 0}


# ------------------------------------------------ eval-harness hardening

def test_draft_grader_never_whitelists_bare_date_pieces():
    """A context date's day and month used to enter the number set on
    their own: an invented '30 Referenzen' rode on a Bindefrist of
    2026-11-30 and '9 Wochen' on 2026-09-15. Full renderings and the
    year alone still pass."""
    from evals.tender_draft_eval import _context_numbers, _numbers

    context = _context_numbers(json.dumps(
        {"frist": "2026-09-15", "bindefrist": "2026-11-30",
         "verfahren": "VgV-2026-0815"}))
    for invented in ("9 Wochen", "30 Referenzen", "11 Monteure"):
        assert _numbers(invented) - context, invented
    for legit in ("15.09.2026", "15.9.2026", "30. November 2026",
                  "im September 2026", "Az. VgV-2026-0815"):
        assert not (_numbers(legit) - context), legit


def test_extract_scores_entry_records_hallucinations(tmp_path, monkeypatch):
    """Hallucinations are excluded from accuracy by construction, so an
    entry without them read identical for a clean run and one that
    invents values."""
    import evals.run as run_mod

    monkeypatch.setattr(run_mod, "SCORES_PATH", tmp_path / "scores.json")
    run_mod.update_scores_json(
        "extract", "m", 9, "run-1",
        {"overall": {"accuracy": 1.0},
         "fields": {"anschluss": {"correct": 16, "total": 16,
                                  "hallucinated": 8}},
         "positions": {"missing": 0, "hallucinated": 2}},
        mode="live")
    entry = json.loads((tmp_path / "scores.json").read_text())["extract/m/v9"]
    assert entry["hallucinated"] == 8
    assert entry["positions"] == {"missing": 0, "hallucinated": 2}


def test_a_self_test_never_replaces_a_model_scored_entry(tmp_path,
                                                        monkeypatch):
    """`classify --model kimi-k3 --replay golden` overwrote the pack's LIVE
    qualification with mode 'self-test' and the prompt-eval gate failed
    the pack. A self-test may refresh a self-test entry or create one,
    never replace a live (or grandfathered pack) entry."""
    import evals.run as run_mod

    scores_path = tmp_path / "scores.json"
    prompts = tmp_path / "prompts"
    (prompts / "classify" / "m").mkdir(parents=True)
    (prompts / "classify" / "m" / "v1.md").write_text("pack")
    (prompts / "classify" / "m" / "v2.md").write_text("pack")
    monkeypatch.setattr(run_mod, "SCORES_PATH", scores_path)
    monkeypatch.setattr(run_mod, "PROMPTS_ROOT", prompts)
    scores_path.write_text(json.dumps({
        "classify/m/v1": {"mode": "live", "overall": 1.0, "eval_run": "L"},
        "classify/m/v2": {"overall": 1.0, "eval_run": "G"},     # grandfathered
        "extract/reference/v0": {"mode": "self-test", "eval_run": "S"},
    }))
    result = {"classify_accuracy": 1.0, "correct": 28, "cases": 28,
              "traps_correct": "12/12", "failed": 0, "confident_wrong": 0}
    assert run_mod.update_scores_json("classify", "m", 1, "run-2", result,
                                      mode="self-test") == "kept"
    assert run_mod.update_scores_json("classify", "m", 2, "run-3", result,
                                      mode="self-test") == "kept"
    data = json.loads(scores_path.read_text())
    assert data["classify/m/v1"]["eval_run"] == "L"
    assert data["classify/m/v2"]["eval_run"] == "G"
    # a self-test entry is refreshed; a live run always writes
    assert run_mod.update_scores_json(
        "extract", "reference", 0, "run-4",
        {"overall": {"accuracy": 1.0}, "fields": {}},
        mode="self-test") == "updated"
    assert run_mod.update_scores_json("classify", "m", 1, "run-5", result,
                                      mode="live") == "updated"
    data = json.loads(scores_path.read_text())
    assert data["extract/reference/v0"]["eval_run"] == "run-4"
    assert data["classify/m/v1"]["eval_run"] == "run-5"


def test_a_file_replay_never_replaces_a_model_scored_entry(tmp_path,
                                                          monkeypatch):
    """`--replay golden_dump.json` wrote mode 'replay' over the live
    extract/kimi-k3/v4 qualification (0.42 over 1.0 in the reproduction)
    — the self-test bypass through another flag. Only a live run replaces
    a model-scored entry; a replay may fill a slot no live run holds."""
    import evals.run as run_mod

    scores_path = tmp_path / "scores.json"
    prompts = tmp_path / "prompts"
    (prompts / "extract" / "m").mkdir(parents=True)
    for version in (1, 2, 3):
        (prompts / "extract" / "m" / f"v{version}.md").write_text("pack")
    monkeypatch.setattr(run_mod, "SCORES_PATH", scores_path)
    monkeypatch.setattr(run_mod, "PROMPTS_ROOT", prompts)
    scores_path.write_text(json.dumps({
        "extract/m/v1": {"mode": "live", "overall": 1.0, "eval_run": "L"},
        "extract/m/v2": {"overall": 1.0, "eval_run": "G"},   # grandfathered
    }))
    result = {"overall": {"accuracy": 0.42}, "fields": {}}
    for version in (1, 2):
        assert run_mod.update_scores_json("extract", "m", version, "r",
                                          result, mode="replay") == "kept"
    data = json.loads(scores_path.read_text())
    assert data["extract/m/v1"]["eval_run"] == "L"
    assert data["extract/m/v1"]["mode"] == "live"
    assert data["extract/m/v2"]["eval_run"] == "G"
    # a pack no live run scored: written, marked as what it is
    assert run_mod.update_scores_json("extract", "m", 3, "r3", result,
                                      mode="replay") == "updated"
    assert json.loads(scores_path.read_text())["extract/m/v3"]["mode"]         == "replay"


def test_tender_extract_refuses_a_predictions_file():
    """A predictions file was silently ignored: every case ran LIVE
    (billed) and the entry was then labeled mode='replay'."""
    import evals.run as run_mod

    with pytest.raises(SystemExit) as exc:
        run_mod.main(["tender_extract", "--model", "m",
                      "--prompt-version", "1", "--replay", "preds.json"])
    assert "golden" in str(exc.value)


# ------------------------------------------------ contract v4 grading

V4_TRUTH = {
    "ref_date": "2026-07-15",
    "family": "absperrklappe",
    "references_previous": False,
    "lieferadresse": {"text": "Industriestraße 14, 4600 Wels, Österreich",
                      "strasse": "Industriestraße 14", "plz": "4600",
                      "ort": "Wels", "land": "AT"},
    "positions": [
        {"line_no": 1, "quantity": ["4", "Stk"],
         "specs": {"dn": 150, "pn": 16, "werkstoff": "GGG40",
                   "temperatur": [None, 90]}},
    ],
    "gaps": [],
}


def v4_pred(temperatur="max. 90 °C", address=None):
    specs = {"dn": "DN150", "pn": "PN16", "werkstoff": "GGG40"}
    if temperatur is not None:
        specs["temperatur"] = temperatur
    out = pred(specs, quantity="4 Stk")
    if address is not None:
        out["lieferadresse"] = address
    return out


def test_temperature_grades_exact_after_normalization():
    """'max. 90 °C' and 'Betriebstemperatur bis 90 °C' ARE [None, 90];
    dropping the qualifier ('90 °C' = operating AT 90) is a different
    fact — wrong, no partial credit."""
    address = {"text": "Industriestraße 14, 4600 Wels, Österreich",
               "confidence": 0.95}
    for right in ("max. 90 °C", "Betriebstemperatur bis 90 °C",
                  "bis zu 90 Grad", [None, 90]):
        r = grade_extract_case(v4_pred(right, address), V4_TRUTH)
        assert field(r, "temperatur")["correct"] == 1, right
    r = grade_extract_case(v4_pred("90 °C", address), V4_TRUTH)
    assert field(r, "temperatur")["correct"] == 0


def test_unlabeled_temperature_is_a_hallucination():
    r = grade_extract_case(pred({"dn": "DN100", "pn": "PN16",
                                 "werkstoff": "GGG40",
                                 "liefertermin": "KW 35",
                                 "temperatur": "90 °C"}), TRUTH)
    assert field(r, "temperatur")["hallucinated"] == 1
    assert field(r, "temperatur")["total"] == 0


def test_delivery_address_grades_parsed_parts_exactly():
    """The model's span may differ (with or without the Baustelle line);
    the parsed street/PLZ/Ort/Land must equal the label. A missing
    country or a different PLZ is wrong."""
    for text in ("Industriestraße 14, 4600 Wels, Österreich",
                 "Baustelle Nord\nIndustriestraße 14\n4600 Wels\nÖsterreich"):
        r = grade_extract_case(
            v4_pred(address={"text": text, "confidence": 0.9}), V4_TRUTH)
        assert field(r, "lieferadresse")["correct"] == 1, text
    for text in ("Industriestraße 14, 4600 Wels",          # land lost
                 "Industriestraße 14, 4614 Marchtrenk, Österreich"):
        r = grade_extract_case(
            v4_pred(address={"text": text, "confidence": 0.9}), V4_TRUTH)
        assert field(r, "lieferadresse")["correct"] == 0, text
    missing = grade_extract_case(v4_pred(), V4_TRUTH)
    assert field(missing, "lieferadresse") == {
        "correct": 0, "total": 1, "hallucinated": 0}


def test_signature_address_where_none_is_labeled_is_a_hallucination():
    truth = dict(TRUTH, lieferadresse=None)
    r = grade_extract_case(
        dict(pred({"dn": "DN100", "pn": "PN16", "werkstoff": "GGG40",
                   "liefertermin": "KW 35"}),
             lieferadresse={"text": "Gewerbepark 3, 4614 Marchtrenk",
                            "confidence": 0.8}), truth)
    assert field(r, "lieferadresse") == {
        "correct": 0, "total": 0, "hallucinated": 1}
    # absent + absent: not scored at all
    clean = grade_extract_case(pred({"dn": "DN100", "pn": "PN16",
                                     "werkstoff": "GGG40",
                                     "liefertermin": "KW 35"}), truth)
    assert "lieferadresse" not in clean["fields"]


def test_live_extraction_waits_out_a_429_instead_of_scoring_it(monkeypatch):
    """A rate-limited call says nothing about the pack: it used to score
    as an empty extraction (missing positions). Now the runner backs off
    and re-asks; a non-429 failure still gets exactly one retry."""
    import app.extraction as extraction_mod
    import evals.run as run_mod
    from app.extraction import ExtractionResult
    from app.llm import LlmCallFailed

    calls, sleeps = [], []

    def fake_extract(session, text, **kw):
        calls.append(kw)
        if len(calls) == 1:
            raise LlmCallFailed("HTTPStatusError: Client error '429 Too "
                                "Many Requests'")
        return ExtractionResult(references_previous=False, positions=[])

    class Session:
        def commit(self):
            pass

    class Case:
        name = "email_clean_single"

    monkeypatch.setattr(extraction_mod, "extract", fake_extract)
    out = run_mod.live_extract_predictions(Session(), [Case()], "m", 4,
                                           sleep=sleeps.append)
    assert len(calls) == 2 and sleeps == [run_mod.THROTTLE_BACKOFF_S]
    assert out["email_clean_single"]["positions"] == []

    calls.clear()
    sleeps.clear()

    def always_invalid(session, text, **kw):
        calls.append(kw)
        raise extraction_mod.ExtractionInvalid("schema violation: 429 keys")

    monkeypatch.setattr(extraction_mod, "extract", always_invalid)
    run_mod.live_extract_predictions(Session(), [Case()], "m", 4,
                                     sleep=sleeps.append)
    assert len(calls) == 2 and sleeps == []      # no throttle wait

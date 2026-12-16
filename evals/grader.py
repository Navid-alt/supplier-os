"""Deterministic grading — the ratified rules (2026-07-18) as code.

  - Exact match after normalization, no partial credit. Both the prediction
    and the ground-truth label pass through app/normalization.py; their
    .key() identities either match or they don't.
  - Absence semantics: label absent + prediction absent = fine (not scored).
    Label absent + prediction present = HALLUCINATION (counted separately —
    the worst error class). Label present + prediction absent = miss (wrong).
  - Ambiguity: a label list is a candidate set. The prediction matches only
    by producing the same set ("V4A" == ["1.4404","1.4408"]); a single
    member is WRONG — invented precision.
  - Position alignment: by line_no (predictions without line_no are
    numbered by order). A truth position with no prediction counts every
    labeled field as wrong; a predicted position with no truth counterpart
    is a hallucinated position.
  - Gap metric: over-asking (asking for a stated field) is an error, same
    as under-asking. Reported separately from extraction accuracy.
  - Contract v4 fields grade by the same rules: temperatur is a pair
    value like liefertermin ([min, max], exact after normalization);
    lieferadresse is inquiry-level — its parsed parts (street, PLZ, Ort,
    Land) must equal the label's exactly, an address extracted where the
    label has none is a hallucination (the signature-address trap).

No LLM anywhere near this module, by design.
"""

from datetime import date
from decimal import Decimal, InvalidOperation

from app.normalization import (
    AMBIGUOUS,
    OK,
    PAIR_FIELDS,
    address_key,
    normalize,
    normalize_date,
    normalize_quantity,
    parse_address,
)

SPEC_FIELDS = ("dn", "pn", "werkstoff", "anschluss", "medium", "liefertermin",
               "temperatur")


def _address_pred_key(value):
    """Raw extractor output ({text, confidence} or a bare string) is
    parsed exactly like the pipeline parses it; a dict already carrying
    parts is taken as-is."""
    if isinstance(value, str):
        return address_key(parse_address(value))
    if isinstance(value, dict) and value.get("text"):
        return address_key(parse_address(value["text"]))
    if isinstance(value, dict):
        return address_key(value)
    return None


def _label_key(field, value, ref: date):
    """Ground-truth labels are canonical (a meta-test enforces it)."""
    if field in PAIR_FIELDS:
        return (OK, tuple(value))              # [start, end] / [min, max]
    if field == "quantity":
        return (OK, (Decimal(str(value[0])), value[1]))
    if isinstance(value, list):                        # candidate set
        return (AMBIGUOUS, frozenset(str(v) for v in value))
    return normalize(field, value, ref=ref).key()


def _pred_key(field, value, ref: date):
    """Predictions may be raw extractor output OR already-canonical values."""
    if field == "liefertermin":
        if isinstance(value, (list, tuple)) and len(value) == 2:
            return (OK, tuple(value))
        return normalize_date(value, ref).key()
    if field in PAIR_FIELDS:
        if isinstance(value, (list, tuple)) and len(value) == 2:
            return (OK, tuple(value))
        return normalize(field, value, ref=ref).key()
    if field == "quantity":
        if isinstance(value, (list, tuple)) and len(value) == 2:
            try:
                return (OK, (Decimal(str(value[0])), value[1]))
            except InvalidOperation:
                return None
        return normalize_quantity(value).key()
    if isinstance(value, list):
        if len(value) == 1:          # one-member "set" IS the scalar
            return normalize(field, value[0], ref=ref).key()
        members = set()
        for v in value:              # members may be raw ("1,4404")
            n = normalize(field, v, ref=ref)
            members.add(str(n.value) if n.status == OK else str(v))
        return (AMBIGUOUS, frozenset(members))
    return normalize(field, value, ref=ref).key()


def _positions_by_line(positions):
    out = {}
    for i, pos in enumerate(positions or []):
        out[pos.get("line_no", i + 1)] = pos
    return out


def grade_extract_case(prediction: dict, truth: dict) -> dict:
    """Grade one case. Returns per-field tallies plus a flat detail list —
    the detail rows (field, correct, confidence) feed the calibration
    report without re-grading."""
    ref = date.fromisoformat(truth["ref_date"])
    fields: dict[str, dict] = {}
    details = []

    def tally(field):
        return fields.setdefault(
            field, {"correct": 0, "total": 0, "hallucinated": 0})

    truth_pos = _positions_by_line(truth.get("positions"))
    pred_pos = _positions_by_line(prediction.get("positions"))

    for line_no, tpos in truth_pos.items():
        ppos = pred_pos.get(line_no)
        labeled = dict(tpos.get("specs", {}))
        if tpos.get("quantity") is not None:
            labeled["quantity"] = tpos["quantity"]
        for field, tval in labeled.items():
            t = tally(field)
            t["total"] += 1
            correct = False
            if ppos is not None:
                pval = (ppos.get("quantity") if field == "quantity"
                        else ppos.get("specs", {}).get(field))
                if pval is not None:
                    correct = _pred_key(field, pval, ref) == _label_key(
                        field, tval, ref)
            t["correct"] += correct
            details.append({
                "line_no": line_no, "field": field, "correct": correct,
                "confidence": (ppos or {}).get("confidence", {}).get(field),
            })
        # fields the prediction added that the customer never stated
        if ppos is not None:
            for field, pval in (ppos.get("specs") or {}).items():
                if field not in labeled and pval is not None:
                    tally(field)["hallucinated"] += 1
                    details.append({
                        "line_no": line_no, "field": field, "correct": False,
                        "hallucinated": True,
                        "confidence": ppos.get("confidence", {}).get(field),
                    })

    # family is labeled once per case but must be right on every position —
    # the gap-check matrix lookup depends on it
    family = truth.get("family")
    if family:
        for line_no in truth_pos:
            ppos = pred_pos.get(line_no)
            t = tally("product_family")
            t["total"] += 1
            correct = (ppos is not None
                       and ppos.get("product_family") == family)
            t["correct"] += correct
            details.append({"line_no": line_no, "field": "product_family",
                            "correct": correct, "confidence": None})

    missing = [ln for ln in truth_pos if ln not in pred_pos]
    hallucinated = [ln for ln in pred_pos if ln not in truth_pos]

    # references_previous is graded like a field: cheap, and regressions on
    # "wie letztes Mal" detection must show up in the same scorecard.
    t = tally("references_previous")
    t["total"] += 1
    ref_ok = bool(prediction.get("references_previous")) == bool(
        truth.get("references_previous"))
    t["correct"] += ref_ok
    details.append({"line_no": None, "field": "references_previous",
                    "correct": ref_ok, "confidence": None})

    # lieferadresse: inquiry-level, absence semantics of a spec field —
    # label absent + prediction absent is fine and NOT scored
    label = truth.get("lieferadresse")
    predicted = prediction.get("lieferadresse")
    claimed = (predicted.get("confidence")
               if isinstance(predicted, dict) else None)
    if label is not None:
        t = tally("lieferadresse")
        t["total"] += 1
        addr_ok = (predicted is not None
                   and _address_pred_key(predicted) == address_key(label))
        t["correct"] += addr_ok
        details.append({"line_no": None, "field": "lieferadresse",
                        "correct": addr_ok, "confidence": claimed})
    elif predicted is not None:
        tally("lieferadresse")["hallucinated"] += 1
        details.append({"line_no": None, "field": "lieferadresse",
                        "correct": False, "hallucinated": True,
                        "confidence": claimed})

    return {
        "fields": fields,
        "details": details,
        "missing_positions": missing,
        "hallucinated_positions": hallucinated,
    }


def grade_gaps_case(prediction: dict, truth: dict) -> dict:
    """Gap metric with the ratified over-ask penalty. Sets of
    (line_no, field): asking for a stated field is as wrong as failing to
    ask for a missing one."""
    tset = {(g["line_no"], g["field"]) for g in truth.get("gaps", [])}
    pset = {(g["line_no"], g["field"]) for g in prediction.get("gaps", [])}
    return {
        "asked_correct": len(tset & pset),
        "under_asked": sorted(tset - pset),
        "over_asked": sorted(pset - tset),
        "expected": len(tset),
    }


def aggregate(case_results: dict[str, dict]) -> dict:
    """case name -> grade_extract_case result  =>  eval_run.scores dict."""
    totals: dict[str, dict] = {}
    pos_missing = pos_hallucinated = 0
    for res in case_results.values():
        for field, t in res["fields"].items():
            agg = totals.setdefault(
                field, {"correct": 0, "total": 0, "hallucinated": 0})
            for k in ("correct", "total", "hallucinated"):
                agg[k] += t[k]
        pos_missing += len(res["missing_positions"])
        pos_hallucinated += len(res["hallucinated_positions"])
    correct = sum(t["correct"] for t in totals.values())
    total = sum(t["total"] for t in totals.values())
    return {
        "fields": totals,
        "overall": {"correct": correct, "total": total,
                    "accuracy": round(correct / total, 4) if total else None},
        "positions": {"missing": pos_missing,
                      "hallucinated": pos_hallucinated},
    }


def aggregate_gaps(case_results: dict[str, dict]) -> dict:
    asked = sum(r["asked_correct"] for r in case_results.values())
    under = sum(len(r["under_asked"]) for r in case_results.values())
    over = sum(len(r["over_asked"]) for r in case_results.values())
    expected = sum(r["expected"] for r in case_results.values())
    denom = expected + over
    return {
        "asked_correct": asked, "under_asked": under, "over_asked": over,
        "expected": expected,
        "gap_accuracy": round(asked / denom, 4) if denom else 1.0,
    }

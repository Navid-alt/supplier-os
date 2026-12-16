"""Grader for the tender_extract task (T4d) — the ratified grading
philosophy applied to criteria:

  - a gold criterion counts CORRECT only when an extracted criterion
    matches it on family (exact), binds (exact) AND quote (the gold
    must_quote appears in the extracted verbatim_quote, whitespace-
    normalized, casefolded) — exact-match-after-normalization, no
    partial credit
  - extracted criteria matching NO gold and NO optional entry are
    OVER-EXTRACTION and count as errors (the gap metric's over-ask
    rule: inventing demands is as wrong as missing them)
  - `optional` entries absorb legitimately-arguable extractions
    (a Praequalifikation note read as formal criterion) — they count
    neither for nor against
  - accuracy = correct / (gold_total + over_extracted); the trap case
    (zero gold criteria) scores 1.0 only on an empty extraction
"""


def _fold(text: str) -> str:
    return " ".join((text or "").split()).casefold()


def _matches(extracted: dict, wanted: dict) -> bool:
    return (extracted.get("family") == wanted["family"]
            and extracted.get("binds") == wanted["binds"]
            and _fold(wanted["must_quote"]) in
            _fold(extracted.get("verbatim_quote") or ""))


def grade_criteria_case(prediction: dict, gold: dict) -> dict:
    extracted = list(prediction.get("criteria") or [])
    matched_gold = []
    used = set()
    for want in gold.get("criteria") or []:
        hit = next((i for i, e in enumerate(extracted)
                    if i not in used and _matches(e, want)), None)
        matched_gold.append({"want": want, "hit": hit})
        if hit is not None:
            used.add(hit)
    for want in gold.get("optional") or []:
        hit = next((i for i, e in enumerate(extracted)
                    if i not in used and _matches(e, want)), None)
        if hit is not None:
            used.add(hit)        # absorbed: neither reward nor penalty
    over = [e for i, e in enumerate(extracted) if i not in used]
    correct = sum(1 for m in matched_gold if m["hit"] is not None)
    return {
        "gold": len(matched_gold),
        "correct": correct,
        "missed": [m["want"]["must_quote"][:60] for m in matched_gold
                   if m["hit"] is None],
        "over_extracted": [
            {"family": e.get("family"),
             "quote": (e.get("verbatim_quote") or "")[:60]}
            for e in over],
    }


def aggregate_criteria(per_case: dict) -> dict:
    gold = sum(c["gold"] for c in per_case.values())
    correct = sum(c["correct"] for c in per_case.values())
    over = sum(len(c["over_extracted"]) for c in per_case.values())
    denominator = gold + over
    return {
        "criteria_accuracy": (round(correct / denominator, 4)
                              if denominator else None),
        "gold_total": gold,
        "correct": correct,
        "missed": gold - correct,
        "over_extracted": over,
        "cases": len(per_case),
    }

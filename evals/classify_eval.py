"""Grader + runner for the classify task (LLM point #3) — the ratified
grading philosophy applied to reply classification:

  - a case is CORRECT only when the label matches exactly AND the
    evidence is the right sentence: one of the case's `evidence_any`
    phrases appears in the predicted evidence_quote (whitespace-folded,
    casefolded), AND the quote stays inside the decisive sentence(s) —
    the sentences of the reply that carry a gold phrase, adjacent ones
    joined. Containment alone credited a quote of the WHOLE reply (the
    order sentence plus the delivery question on a trap case), so the
    evidence score could not tell naming the sentence from dumping the
    mail. No partial credit.
  - a failed call (schema / verbatim gate / transport after retry) is a
    wrong case, recorded as predicted label 'FAILED' — never skipped
  - the confusion matrix (gold -> predicted -> count) is part of every
    score, so WHICH errors happen is visible, not only how many
  - confident_wrong counts wrong labels at or above the pipeline's
    'unklar' threshold: the dangerous class (a confident 'won' that is
    not an order reaches the reviewer as a proposal); below_threshold
    counts correct labels the pipeline would still show as 'unklar'.
    Both are REPORTED next to accuracy, never blended into it.

Goldens are FILE-driven (evals/golden_cases_classify/*.json, synthetic,
domain label review pending), like the tender goldens."""

import json
import pathlib
import re
import sys
import time

from app.classify import LABELS, reply_input_text

ROOT = pathlib.Path(__file__).resolve().parent.parent
CASES_DIR = ROOT / "evals" / "golden_cases_classify"
FAILED = "FAILED"


def _fold(text: str) -> str:
    return " ".join((text or "").split()).casefold()


# a '.' that ends one of these does not end a sentence
_ABBREVIATIONS = frozenset((
    "nr", "ca", "bzw", "inkl", "exkl", "evtl", "ggf", "pos", "hr", "fr",
    "dr", "ing", "mag", "dipl", "st", "stk", "tel", "str", "usw", "vgl",
    "gem", "lt", "abs", "art", "bzgl", "zzgl", "min", "max", "mfg", "lg",
    "vg", "kw", "etc", "ff", "bspw", "od", "zb", "ua", "dh", "gmbh"))
_BREAK_RE = re.compile(r"\n|(?<=[.!?])[ \t]+")


def _sentences(text: str) -> list[str]:
    """The reply as folded sentences, in order: a line break, or '.', '!'
    or '?' before whitespace, ends one — unless that '.' closes an
    abbreviation or a single letter ('Nr. 4711', 'z. B.') or the next
    part starts in lower case or with a digit. Joined by single spaces
    they are exactly _fold(text)."""
    parts, start = [], 0
    for m in _BREAK_RE.finditer(text or ""):
        parts.append((text[start:m.start()], m.group(0) == "\n"))
        start = m.end()
    parts.append((text[start:], True))
    out, glue = [], False
    for i, (chunk, hard) in enumerate(parts):
        folded = _fold(chunk)
        if not folded:
            glue = False
            continue
        if glue and out:
            out[-1] = f"{out[-1]} {folded}"
        else:
            out.append(folded)
        glue = False
        if hard or not folded.endswith("."):
            continue
        words = folded[:-1].replace(".", " ").split()
        last = words[-1] if words else ""
        following = parts[i + 1][0].lstrip()[:1] if i + 1 < len(parts) else ""
        glue = (last in _ABBREVIATIONS or len(last) == 1
                or following.isdigit() or following.islower())
    return out


def evidence_windows(text: str, phrases: list[str]) -> list[str]:
    """The stretches of the reply a quote may come from: each maximal
    run of adjacent sentences that carry a gold phrase (a phrase spanning
    a sentence break marks both)."""
    sentences = _sentences(text)
    spans, pos = [], 0
    for sentence in sentences:
        spans.append((pos, pos + len(sentence)))
        pos += len(sentence) + 1
    joined = " ".join(sentences)
    decisive = set()
    for phrase in phrases:
        needle = _fold(phrase)
        if not needle:
            continue
        for m in re.finditer(re.escape(needle), joined):
            decisive |= {i for i, (a, b) in enumerate(spans)
                         if a < m.end() and m.start() < b}
    windows, run = [], []
    for i in range(len(sentences)):
        if i in decisive:
            run.append(sentences[i])
        elif run:
            windows.append(" ".join(run))
            run = []
    if run:
        windows.append(" ".join(run))
    return windows


def evidence_matches(evidence: str, case: dict) -> bool:
    """A gold phrase is in the quote, and the quote lies inside the
    decisive sentence(s) of the reply. A case without its reply text
    (hand-built grader fixtures) falls back to containment."""
    quote = _fold(evidence)
    if not any(_fold(e) in quote for e in case["evidence_any"]):
        return False
    if case.get("body") is None and case.get("subject") is None:
        return True
    return any(quote in window for window in
               evidence_windows(case_input(case), case["evidence_any"]))


def load_cases(directory: pathlib.Path = CASES_DIR) -> list[dict]:
    paths = sorted(directory.glob("*.json"))
    if not paths:
        sys.exit(f"no golden cases in {directory}")
    return [json.loads(p.read_text(encoding="utf-8")) for p in paths]


def case_input(case: dict) -> str:
    """The exact text the pipeline would show the model for this reply."""
    return reply_input_text(case.get("subject"), case.get("body"),
                            case.get("attachments"))


def golden_prediction(case: dict) -> dict:
    """Gold labels reshaped as a perfect prediction (self-test mode)."""
    return {"label": case["label"], "confidence": 1.0,
            "evidence_quote": case["evidence_any"][0]}


def grade_classify_case(prediction: dict | None, case: dict,
                        min_confidence: float = 0.85) -> dict:
    predicted = (prediction or {}).get("label") or FAILED
    evidence = (prediction or {}).get("evidence_quote") or ""
    confidence = (prediction or {}).get("confidence")
    label_ok = predicted == case["label"]
    evidence_ok = evidence_matches(evidence, case)
    return {
        "gold": case["label"],
        "predicted": predicted,
        "confidence": confidence,
        "label_ok": label_ok,
        "evidence_ok": evidence_ok,
        "correct": label_ok and evidence_ok,
        "trap": bool(case.get("trap")),
        "confident_wrong": (not label_ok and predicted != FAILED
                            and confidence is not None
                            and confidence >= min_confidence),
        "below_threshold": (label_ok and confidence is not None
                            and confidence < min_confidence),
        "evidence": evidence[:120],
    }


def aggregate_classify(per_case: dict) -> dict:
    total = len(per_case)
    confusion: dict[str, dict[str, int]] = {}
    for graded in per_case.values():
        row = confusion.setdefault(graded["gold"], {})
        row[graded["predicted"]] = row.get(graded["predicted"], 0) + 1
    correct = sum(g["correct"] for g in per_case.values())
    traps = [g for g in per_case.values() if g["trap"]]
    return {
        "classify_accuracy": round(correct / total, 4) if total else None,
        "correct": correct,
        "cases": total,
        "label_correct": sum(g["label_ok"] for g in per_case.values()),
        "evidence_correct": sum(g["evidence_ok"] for g in per_case.values()),
        "traps_correct": f"{sum(g['correct'] for g in traps)}/{len(traps)}",
        "failed": sum(g["predicted"] == FAILED for g in per_case.values()),
        "confident_wrong": sum(g["confident_wrong"]
                               for g in per_case.values()),
        "below_threshold": sum(g["below_threshold"]
                               for g in per_case.values()),
        "confusion": confusion,
    }


def print_classify_scores(scores: dict) -> None:
    print(f"\nclassify metric: {scores['correct']}/{scores['cases']} cases "
          f"(label {scores['label_correct']}, evidence "
          f"{scores['evidence_correct']}), traps {scores['traps_correct']}, "
          f"{scores['failed']} failed call(s), "
          f"{scores['confident_wrong']} CONFIDENTLY WRONG, "
          f"{scores['below_threshold']} correct-but-unklar")
    labels = list(LABELS) + [FAILED]
    corner = "gold / pred"
    print(f"\n{corner:<14}" + "".join(f"{lbl[:11]:>12}" for lbl in labels))
    for gold in LABELS:
        row = scores["confusion"].get(gold, {})
        print(f"{gold:<14}" + "".join(f"{row.get(lbl, 0):>12}" for lbl in labels))
    acc = scores["classify_accuracy"]
    print(f"\nclassify accuracy: {acc:.0%}" if acc is not None
          else "\nclassify accuracy: -")


THROTTLE_WAIT_S = 150
MAX_THROTTLE_WAITS = 6


def _throttled(exc: Exception) -> bool:
    return "429" in str(exc)


def run_classify(session, cases, model, version, replay,
                 min_confidence: float = 0.85, sleep=time.sleep):
    """Live classification per case (one retry — parity with the
    pipeline's RQ policy), or the replay self-test (predictions from
    the gold labels must grade 100%).

    A provider 429 is the shared account's rate limit, not the model's
    answer: it is waited out (bounded) instead of scored — a throttled
    run used to read as a string of failed cases."""
    from app.classify import ClassifyInvalid, classify_reply
    from app.llm import LlmCallFailed

    per_case = {}
    for case in cases:
        if replay == "golden":
            prediction = golden_prediction(case)
        else:
            prediction, note = None, None
            attempts = waits = 0
            while attempts < 2:
                try:
                    classified = classify_reply(
                        session, case_input(case), model=model,
                        prompt_version=version)
                    prediction = classified.result.model_dump()
                    note = (f"{prediction['label']} "
                            f"({prediction['confidence']:.2f})"
                            + (" (retried)" if attempts else ""))
                    break
                except LlmCallFailed as e:
                    session.commit()
                    if _throttled(e) and waits < MAX_THROTTLE_WAITS:
                        waits += 1
                        print(f"  {case['name']}: 429 — waiting "
                              f"{THROTTLE_WAIT_S}s ({waits})", flush=True)
                        sleep(THROTTLE_WAIT_S)
                        continue
                    attempts += 1
                    note = f"FAILED after retry: {str(e)[:80]}"
                except ClassifyInvalid as e:
                    session.commit()
                    attempts += 1
                    note = f"FAILED after retry: {str(e)[:80]}"
            session.commit()   # llm_call rows survive regardless
            print(f"  {case['name']}: {note} [gold {case['label']}]",
                  flush=True)
        per_case[case["name"]] = grade_classify_case(
            prediction, case, min_confidence)
    return per_case, aggregate_classify(per_case)

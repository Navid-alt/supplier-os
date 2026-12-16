"""Eval runner CLI — the scorecard machine.

    python -m evals.run extract  --model <M> --prompt-version <N> --replay golden
    python -m evals.run extract  --model <M> --prompt-version <N> --replay preds.json
    python -m evals.run gap_check --model <M> --prompt-version <N> --replay preds.json
    python -m evals.run classify --model <M> --prompt-version <N> [--replay golden]

Flow: load golden cases (DB) -> obtain stage output -> grade (exact match
after normalization) -> write a permanent eval_run row -> print per-field
diff vs the previous run of the same task+model -> update evals/scores.json
(the file the CI prompt gate checks).

Stage output sources:
  --replay golden       predictions synthesized from ground truth. Must
                        score 100% — this is the harness's own self-test.
  --replay <file.json>  {case_name: prediction} produced by any stage run.
                        This is also how real extractor output gets graded
                        from Session 2 on: run the stage, dump predictions,
                        replay them here. Graded into its eval_run row; it
                        never replaces a model-scored scores.json entry and
                        never satisfies the prompt gate — a file's
                        provenance is unknowable (gold labels dumped to
                        JSON score 100%). Only a live run qualifies a
                        pack.
Live stage execution lands with the first wired provider + scored prompt
pack (Session 2); this runner deliberately predates it.

LLM_PROVIDER=recorded (the demo's replay of recorded responses) is
refused for every run that would call the model: a replay of recordings
must never become a model score in scores.json.
"""

import argparse
import json
import pathlib
import subprocess
import sys
from datetime import datetime, timezone

from sqlalchemy import select

from app.db import SessionLocal
from app.models import EvalRun, GoldenCase, PromptVersion
from evals.grader import (
    aggregate,
    aggregate_gaps,
    grade_extract_case,
    grade_gaps_case,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCORES_PATH = ROOT / "evals" / "scores.json"
PROMPTS_ROOT = ROOT / "prompts"

TASKS = ("extract", "gap_check", "draft", "match", "tender_extract",
         "tender_draft", "classify")
# tasks whose non-replay run calls the model (gap_check and match are
# deterministic engines); draft and tender_draft have no replay mode
LLM_TASKS = ("extract", "draft", "classify", "tender_extract",
             "tender_draft")


def calls_model(task: str, replay: str | None) -> bool:
    return task in LLM_TASKS and (task in ("draft", "tender_draft")
                                  or not replay)


def refuse_recorded_provider(task: str, replay: str | None) -> None:
    """LLM_PROVIDER=recorded answers from recordings of an earlier live
    run: scoring that would turn a replay into a model score in
    scores.json — the one thing the eval gate exists to prevent."""
    from app.llm import is_recorded, replays_recordings
    if replays_recordings() and calls_model(task, replay):
        which = ("LLM_PROVIDER=recorded" if is_recorded()
                 else "LLM_RECORD_REUSE (recorded answers reused)")
        sys.exit(f"evals.run: {which} — eine Wiedergabe von "
                 "Aufzeichnungen ist nie eine Modellbewertung. Für einen "
                 "Live-Lauf LLM_PROVIDER auf den echten Anbieter setzen "
                 "und LLM_RECORD_REUSE leer lassen.")


def _git_sha():
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
            text=True, timeout=10, check=True,
        ).stdout.strip()
    except Exception:
        return None


def _golden_prediction(truth: dict) -> dict:
    """Ground truth reshaped as a perfect prediction (self-test mode)."""
    return {
        "positions": [
            {"line_no": p["line_no"], "quantity": p.get("quantity"),
             "product_family": truth.get("family"),
             "specs": dict(p.get("specs", {}))}
            for p in truth.get("positions", [])
        ],
        "references_previous": truth.get("references_previous", False),
        # the label's verbatim text goes through the SAME parser the
        # pipeline uses — a parser regression fails the self-test
        "lieferadresse": truth.get("lieferadresse"),
        "gaps": [dict(g) for g in truth.get("gaps", [])],
    }


def _case_input_text(case_name: str) -> str:
    """Extraction-stage input: email body for emails, parsed text otherwise
    — the same shapes the pipeline worker assembles."""
    case_dir = ROOT / "evals" / "golden_cases" / case_name
    for fname in ("input.txt", "parsed.txt"):
        path = case_dir / fname
        if path.exists():
            return path.read_text(encoding="utf-8")
    sys.exit(f"{case_name}: no input.txt/parsed.txt for live extraction")


def live_gap_predictions(session, cases):
    """The gap ENGINE (deterministic) over golden ground-truth positions —
    isolates the engine from extraction quality."""
    from app.gap_check import check_positions, load_matrix

    matrix = load_matrix(session)
    predictions = {}
    for case in cases:
        truth = case.ground_truth
        positions = [
            {"line_no": p["line_no"],
             "product_family": truth.get("family"),
             "specs": p.get("specs", {}),
             "quantity": p.get("quantity")}
            for p in truth.get("positions", [])
        ]
        report = check_positions(positions, matrix)
        predictions[case.name] = {"gaps": report.missing}
        extra = (f", {len(report.verify)} verify" if report.verify else "")
        print(f"  {case.name}: {len(report.missing)} gap(s){extra}")
    return predictions


def live_match_and_grade(session, cases):
    """The matcher (deterministic) over golden positions vs the labeled
    article numbers. A FALSE MATCH (confidently chose the wrong product,
    or chose where the label says none is choosable) is the worst error
    class this product can produce."""
    from sqlalchemy import select

    from app.matching import MatchingRules, match_position
    from app.models import CatalogImportBatch
    from app.workers.matching import _load_products

    # deployment exclusion rules are NOT part of the exam: the labels
    # assume the seed catalog alone, whatever config/ holds on this box
    rules = MatchingRules()

    batch = session.execute(
        select(CatalogImportBatch).where(CatalogImportBatch.active)
        .order_by(CatalogImportBatch.created_at.desc())).scalars().first()
    products = _load_products(session, batch.id)

    per_case, correct, total, false_matches, missed = {}, 0, 0, 0, 0
    for case in cases:
        truth = case.ground_truth
        rows = []
        for p in truth.get("positions", []):
            want = p.get("match_article_no")
            result = match_position(
                {"line_no": p["line_no"],
                 "product_family": truth.get("family"),
                 "specs": p.get("specs", {}), "free_text": None}, products,
                rules)
            got = result.chosen.article_no if result.chosen else None
            total += 1
            ok = got == want
            correct += ok
            if not ok:
                false_matches += got is not None
                missed += got is None
            rows.append({"line_no": p["line_no"], "want": want,
                         "got": got, "correct": ok,
                         "candidates": len(result.candidates)})
        per_case[case.name] = rows
        bad = [r for r in rows if not r["correct"]]
        print(f"  {case.name}: {len(rows) - len(bad)}/{len(rows)} ok"
              + (f"  MISS {bad}" if bad else ""))
    scores = {"correct": correct, "total": total,
              "false_matches": false_matches, "missed": missed,
              "match_accuracy": round(correct / total, 4) if total else None}
    return per_case, scores


# every gap case is drafted in both customer languages (same truth,
# context.language de and en) — the golden composition itself is pinned
# and never grows for this
DRAFT_LANGUAGES = ("de", "en")
# the draft task's own 429 policy (the account throttles after a heavy
# live day): wait it out for at least ten minutes, bounded
DRAFT_THROTTLE_BACKOFF_S = 600
DRAFT_THROTTLE_MAX_WAITS = 5


def _draft_context_from_truth(truth: dict, matrix: dict,
                              language: str = "de") -> dict:
    """The context the pipeline's build_context would hand the model for
    this truth, in `language` — labels through the same question_label
    the worker uses, so what gets scored is what runs."""
    from app.customer_language import unit_label
    from app.drafting import DEFAULT_SUBJECT, question_label
    family = truth.get("family")

    def label(field_name):
        return question_label(matrix, family, field_name, language)

    def menge(p):
        if not p.get("quantity"):
            return None
        parts = [str(x) for x in p["quantity"]]
        if len(parts) == 2:
            parts[1] = unit_label(parts[1], language)
        return " ".join(parts)

    return {
        "original_betreff": DEFAULT_SUBJECT[language],
        "positionen": [
            {"position": p["line_no"], "familie": family,
             "menge": menge(p),
             "angaben": p.get("specs", {}), "quelle": None}
            for p in truth.get("positions", [])
        ],
        "fragen": [
            {"position": g["line_no"], "art": "fehlend",
             "frage_nach": label(g["field"])}
            for g in truth.get("gaps", [])
        ] + ([{"position": truth["trap"].get("line_no", 1),
               "art": "bestaetigen",
               "frage_nach": label(truth["trap"]["field"]),
               "genannter_wert": str(
                   truth["positions"][0]["specs"][truth["trap"]["field"]])}]
             if truth.get("trap") else []),
        "language": language,
    }


def live_draft_predictions(session, cases, model, version, sleep=None,
                           languages=DRAFT_LANGUAGES):
    """Live drafts for every case that has something to ask, in every
    customer language, graded by the rubric (see evals/draft_eval.py).
    One retry per draft (parity with the pipeline's RQ policy); a 429
    is waited out instead of scored — a throttled call says nothing
    about the pack. The drafted text is kept next to its grade: a live
    draft cannot be replayed."""
    import time

    from app.drafting import DraftInvalid, draft_from_context
    from app.gap_check import load_matrix
    from app.llm import LlmCallFailed
    from evals.draft_eval import CHECKS_PER_DRAFT, rubric

    sleep = sleep or time.sleep
    matrix = load_matrix(session)
    results = {}
    for case in cases:
        truth = case.ground_truth
        for language in languages:
            context = _draft_context_from_truth(truth, matrix, language)
            if not context["fragen"]:
                continue
            key = f"{case.name}[{language}]"
            note = None
            attempt = waits = 0
            while attempt < 2:
                attempt += 1
                try:
                    draft = draft_from_context(session, context, model=model,
                                               prompt_version=version)
                    results[key] = rubric(draft.subject, draft.body, context)
                    results[key]["draft"] = {"subject": draft.subject,
                                             "body": draft.body}
                    break
                except (DraftInvalid, LlmCallFailed) as e:
                    note = str(e)[:120]
                    if _throttled(e) and waits < DRAFT_THROTTLE_MAX_WAITS:
                        waits += 1
                        attempt -= 1
                        session.commit()    # the failed llm_call row stays
                        print(f"  {key}: HTTP 429 — waiting "
                              f"{DRAFT_THROTTLE_BACKOFF_S}s ({waits}/"
                              f"{DRAFT_THROTTLE_MAX_WAITS})", flush=True)
                        sleep(DRAFT_THROTTLE_BACKOFF_S)
            if key not in results:
                results[key] = {"checks": {}, "passed": 0,
                                "total": CHECKS_PER_DRAFT, "error": note}
            session.commit()
            print(f"  {key}: {results[key]['passed']}"
                  f"/{results[key]['total']} checks"
                  + (f"  FAILED {note}" if "error" in results[key] else ""),
                  flush=True)
    return results


THROTTLE_BACKOFF_S = 150      # Moonshot 429s clear after ~2 minutes
THROTTLE_MAX_WAITS = 3


def _throttled(exc) -> bool:
    from app.llm import LlmCallFailed
    return isinstance(exc, LlmCallFailed) and "429" in str(exc)


def live_extract_predictions(session, cases, model, version, sleep=None):
    import time

    from app.extraction import ExtractionInvalid, extract
    from app.llm import LlmCallFailed

    sleep = sleep or time.sleep
    predictions = {}
    for case in cases:
        text = _case_input_text(case.name)
        note = None
        attempt = waits = 0
        while attempt < 2:      # one retry — parity with the pipeline's RQ
            attempt += 1        # policy, keeps transport blips out of scores
            try:
                result = extract(session, text, model=model,
                                 prompt_version=version)
                predictions[case.name] = result.model_dump()
                note = (f"{len(result.positions)} position(s)"
                        + (" (retried)" if attempt == 2 else ""))
                break
            except (ExtractionInvalid, LlmCallFailed) as e:
                note = f"FAILED after retry: {str(e)[:80]}"
                # a rate-limited call says nothing about the pack: a
                # throttled run used to score as missing positions and
                # needed a manual rerun. Wait it out instead (bounded).
                if _throttled(e) and waits < THROTTLE_MAX_WAITS:
                    waits += 1
                    attempt -= 1
                    session.commit()    # the failed llm_call row stays
                    print(f"  {case.name}: HTTP 429 — waiting "
                          f"{THROTTLE_BACKOFF_S}s ({waits}/"
                          f"{THROTTLE_MAX_WAITS})", flush=True)
                    sleep(THROTTLE_BACKOFF_S)
        if case.name not in predictions:
            # still failing -> scores as an empty extraction: visible, honest
            predictions[case.name] = {"references_previous": False,
                                      "positions": []}
        session.commit()  # llm_call rows survive regardless of what follows
        print(f"  {case.name}: {note}")
    return predictions


def load_cases(session):
    rows = session.execute(
        select(GoldenCase).order_by(GoldenCase.name)).scalars().all()
    if not rows:
        sys.exit("no golden_case rows — run: python -m scripts.load_golden_cases")
    return rows


def load_tender_cases(subdir="golden_cases_tender"):
    """Tender goldens are FILE-driven (criteria-labeled text blocks /
    draft contexts), never golden_case rows (that composition is
    pinned)."""
    directory = ROOT / "evals" / subdir
    cases = sorted(directory.glob("*.json"))
    if not cases:
        sys.exit(f"no golden cases in evals/{subdir}/")
    return [json.loads(p.read_text(encoding="utf-8")) for p in cases]


def run_tender_draft(session, cases, model, version):
    """Live drafts graded by the rubric (evals/tender_draft_eval.py) —
    live-only like the quote-draft task; there is nothing honest to
    replay for generative text."""
    from app.llm import LlmCallFailed
    from app.tenders.llm_draft import DraftInvalid, draft_tender_text
    from evals.tender_draft_eval import aggregate_drafts, grade_draft_case

    per_case = {}
    for case in cases:
        draft = None
        note = None
        for attempt in (1, 2):
            try:
                result = draft_tender_text(session, case["context"],
                                           model=model,
                                           prompt_version=version)
                draft = result.model_dump()
                note = (f"{len(result.text.split())} Wörter"
                        + (" (retried)" if attempt == 2 else ""))
                break
            except (DraftInvalid, LlmCallFailed) as e:
                note = f"FAILED after retry: {str(e)[:80]}"
        session.commit()
        if draft is None:
            total = 6 if case["context"].get("frage") else 8
            per_case[case["name"]] = {"checks": {}, "passed": 0,
                                      "total": total, "error": note}
        else:
            per_case[case["name"]] = grade_draft_case(
                draft, case)
            # keep WHAT was graded: a live draft cannot be replayed, so
            # without it a grader change could never be re-checked
            # against the outputs that qualified the pack
            per_case[case["name"]]["draft"] = draft
        print(f"  {case['name']}: {note} -> "
              f"{per_case[case['name']]['passed']}"
              f"/{per_case[case['name']]['total']}")
    return per_case, aggregate_drafts(per_case)


def run_tender_extract(session, cases, model, version, replay):
    """Live tender_extract per case (retry parity with the pipeline), or
    the replay self-test (predictions synthesized from gold labels must
    grade 100%)."""
    from app.llm import LlmCallFailed
    from app.tenders.llm_extract import CriteriaInvalid, extract_criteria
    from evals.tender_eval import aggregate_criteria, grade_criteria_case

    per_case = {}
    for case in cases:
        if replay == "golden":
            prediction = {"criteria": [
                {"family": g["family"], "binds": g["binds"],
                 "verbatim_quote": g["must_quote"], "confidence": 1.0}
                for g in case["criteria"]]}
        else:
            prediction = {"criteria": []}
            note = None
            for attempt in (1, 2):
                try:
                    result = extract_criteria(
                        session, case["text"], model=model,
                        prompt_version=version)
                    prediction = result.model_dump()
                    note = (f"{len(result.criteria)} criteria"
                            + (" (retried)" if attempt == 2 else ""))
                    break
                except (CriteriaInvalid, LlmCallFailed) as e:
                    note = f"FAILED after retry: {str(e)[:80]}"
            session.commit()   # llm_call rows survive regardless
            print(f"  {case['name']}: {note}")
        per_case[case["name"]] = grade_criteria_case(prediction, case)
    return per_case, aggregate_criteria(per_case)


def get_predictions(cases, replay):
    if replay == "golden":
        return {c.name: _golden_prediction(c.ground_truth) for c in cases}
    data = json.loads(pathlib.Path(replay).read_text(encoding="utf-8"))
    missing = [c.name for c in cases if c.name not in data]
    if missing:
        sys.exit(f"replay file lacks predictions for: {', '.join(missing)}")
    return data


def previous_run(session, task, model):
    return session.execute(
        select(EvalRun).where(EvalRun.task == task, EvalRun.model == model)
        .order_by(EvalRun.created_at.desc()).limit(1)
    ).scalars().first()


def print_scores(task, scores, prev_scores):
    if task == "extract":
        prev_fields = (prev_scores or {}).get("fields", {})
        print(f"\n{'field':<22}{'score':>10}{'accuracy':>10}{'diff':>18}")
        for field, t in sorted(scores["fields"].items()):
            acc = t["correct"] / t["total"] if t["total"] else None
            diff = ""
            if field in prev_fields:
                p = prev_fields[field]
                diff = f"prev {p['correct']}/{p['total']}"
                delta = t["correct"] - p["correct"]
                if delta:
                    diff += f" ({'+' if delta > 0 else ''}{delta})"
            halluc = (f"  !{t['hallucinated']} hallucinated"
                      if t["hallucinated"] else "")
            acc_s = f"{acc:.0%}" if acc is not None else "-"
            print(f"{field:<22}{t['correct']:>6}/{t['total']:<3}"
                  f"{acc_s:>10}{diff:>18}{halluc}")
        o, p = scores["overall"], scores["positions"]
        print(f"{'OVERALL':<22}{o['correct']:>6}/{o['total']:<3}"
              f"{o['accuracy']:>10.0%}" if o["accuracy"] is not None else "")
        if p["missing"] or p["hallucinated"]:
            print(f"positions: {p['missing']} missing, "
                  f"{p['hallucinated']} hallucinated")
    elif "match_accuracy" in scores:
        print(f"\nmatch metric: {scores['correct']}/{scores['total']} "
              f"positions, {scores['false_matches']} FALSE MATCH(ES), "
              f"{scores['missed']} missed")
        print(f"match accuracy: {scores['match_accuracy']:.0%}")
    elif "gap_accuracy" in scores:
        print(f"\ngap metric: {scores['asked_correct']}/{scores['expected']} "
              f"asked correctly, {scores['under_asked']} under-asked, "
              f"{scores['over_asked']} OVER-asked (errors, ratified)")
        print(f"gap accuracy: {scores['gap_accuracy']:.0%}")
    elif "classify_accuracy" in scores:
        from evals.classify_eval import print_classify_scores
        print_classify_scores(scores)
    elif "criteria_accuracy" in scores:
        acc = scores["criteria_accuracy"]
        print(f"\ncriteria metric: {scores['correct']}/"
              f"{scores['gold_total']} gold criteria found, "
              f"{scores['missed']} missed, "
              f"{scores['over_extracted']} OVER-extracted (errors)")
        print(f"criteria accuracy: {acc:.0%}"
              if acc is not None else "criteria accuracy: -")
    else:
        print(f"\ndraft rubric: {scores['checks_passed']}"
              f"/{scores['checks_total']} checks over "
              f"{scores['cases']} draft(s) "
              f"({scores['overall']:.0%})" if scores["overall"] is not None
              else "\nno drafts produced")


def _model_scored(entry: dict | None, task, model, version) -> bool:
    """The entry is what lets a prompt pack through the eval gate: scored
    live, or a grandfathered (mode-less) entry of an existing pack."""
    if not entry:
        return False
    if entry.get("mode") == "live":
        return True
    pack = PROMPTS_ROOT / task / model / f"v{version}.md"
    return entry.get("mode") is None and pack.exists()


def update_scores_json(task, model, version, run_id, scores,
                       mode=None) -> str:
    """Writes the entry; returns 'updated' or 'kept'. Only a LIVE run
    replaces a model-scored entry. A --replay golden self-test used to
    overwrite a qualified pack's live entry with mode 'self-test' (and the
    CI gate then failed the pack); a --replay <file> run still overwrote
    it with mode 'replay' — and a file is anything: the gold labels
    dumped to JSON, or recorded-provider output. Neither exercised the
    model. Their result stays in the eval_run row."""
    from app.llm import replays_recordings
    if mode == "live" and task in LLM_TASKS and replays_recordings():
        # belt and braces behind main()'s refusal: whatever path got
        # here, a recorded-provider run never writes a model score
        raise RuntimeError(
            f"{task}/{model}/v{version}: LLM_PROVIDER=recorded — "
            f"scores.json bleibt unverändert")
    data = {}
    if SCORES_PATH.exists():
        data = json.loads(SCORES_PATH.read_text(encoding="utf-8"))
    key = f"{task}/{model}/v{version}"
    if mode != "live" and _model_scored(data.get(key), task, model,
                                        version):
        print(f"scores.json: {key} keeps its model-scored entry — a "
              f"{mode or 'non-live'} run never replaces it "
              f"(result in eval_run {run_id})")
        return "kept"
    entry = {"eval_run": str(run_id),
             "date": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    # Record HOW the pack was scored. A --replay golden run synthesizes
    # predictions from the gold labels: it self-tests the grader, it does
    # NOT exercise the model, so it must never be what lets a prompt pack
    # through the eval gate (check_prompt_evals).
    if mode:
        entry["mode"] = mode
    if task == "extract":
        entry["overall"] = scores["overall"]["accuracy"]
        entry["fields"] = {f: f"{t['correct']}/{t['total']}"
                           for f, t in sorted(scores["fields"].items())}
        # hallucinations are EXCLUDED from accuracy by construction and
        # fields on invented positions are never graded — without these
        # keys a run that invents values wrote the same entry as a clean
        # one (match records false_matches, tender_extract over_extracted
        # on the same principle)
        entry["hallucinated"] = sum(t.get("hallucinated", 0)
                                    for t in scores["fields"].values())
        positions = scores.get("positions") or {}
        entry["positions"] = {"missing": positions.get("missing", 0),
                              "hallucinated": positions.get("hallucinated",
                                                            0)}
    elif "gap_accuracy" in scores:
        entry["gap_accuracy"] = scores["gap_accuracy"]
    elif "match_accuracy" in scores:
        entry["overall"] = scores["match_accuracy"]
        entry["false_matches"] = scores["false_matches"]
    elif "classify_accuracy" in scores:
        entry["overall"] = scores["classify_accuracy"]
        entry["correct"] = f"{scores['correct']}/{scores['cases']}"
        entry["traps"] = scores["traps_correct"]
        entry["failed"] = scores["failed"]
        entry["confident_wrong"] = scores["confident_wrong"]
    elif "criteria_accuracy" in scores:
        entry["overall"] = scores["criteria_accuracy"]
        entry["over_extracted"] = scores["over_extracted"]
        entry["found"] = f"{scores['correct']}/{scores['gold_total']}"
    else:
        entry["overall"] = scores["overall"]
        entry["checks"] = f"{scores['checks_passed']}/{scores['checks_total']}"
    data[key] = entry
    SCORES_PATH.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n",
                           encoding="utf-8")
    return "updated"


def run_classify_task(session, args):
    """classify (LLM point #3): file-driven goldens, live or the
    replay-golden self-test; same eval_run/scores.json bookkeeping as
    every task."""
    from app.config import settings
    from evals.classify_eval import load_cases as load_classify_cases
    from evals.classify_eval import run_classify

    if args.replay and args.replay != "golden":
        sys.exit("classify replays only 'golden' (the self-test) — omit "
                 "--replay for a live run")
    cases = load_classify_cases()
    mode = ("self-test" if args.replay == "golden"
            else f"live {args.model} pack v{args.prompt_version}")
    print(f"classify ({mode}), {len(cases)} cases")
    per_case, scores = run_classify(
        session, cases, args.model, args.prompt_version, args.replay,
        min_confidence=settings.classify_min_confidence)
    prev = previous_run(session, "classify", args.model)
    pv = session.execute(
        select(PromptVersion).where(
            PromptVersion.task == "classify",
            PromptVersion.model == args.model,
            PromptVersion.version == args.prompt_version)).scalars().first()
    run = EvalRun(task="classify", model=args.model,
                  prompt_version_id=pv.id if pv else None,
                  git_sha=_git_sha(), scores=scores, per_case=per_case,
                  case_count=len(cases))
    session.add(run)
    session.commit()
    print_scores("classify", scores, prev.scores if prev else None)
    outcome = update_scores_json(
        "classify", args.model, args.prompt_version, run.id, scores,
        mode=("self-test" if args.replay == "golden" else "live"))
    print(f"\neval_run {run.id} written ({len(cases)} cases), "
          f"scores.json {outcome}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="evals.run")
    ap.add_argument("task", choices=TASKS)
    ap.add_argument("--model", required=True)
    ap.add_argument("--prompt-version", type=int, required=True)
    ap.add_argument("--replay",
                    help='"golden" (self-test) or a predictions JSON file; '
                         "omit for LIVE stage execution (extract only)")
    args = ap.parse_args(argv)
    refuse_recorded_provider(args.task, args.replay)

    session = SessionLocal()
    try:
        if args.task == "classify":
            run_classify_task(session, args)
            return
        if args.task in ("tender_extract", "tender_draft"):
            if args.task == "tender_draft":
                if args.replay:
                    sys.exit("tender_draft has no replay mode — drafts "
                             "are graded live")
                tender_cases = load_tender_cases(
                    "golden_cases_tender_draft")
                print(f"tender_draft (live {args.model} pack "
                      f"v{args.prompt_version}), {len(tender_cases)} "
                      f"cases")
                per_case, scores = run_tender_draft(
                    session, tender_cases, args.model,
                    args.prompt_version)
            else:
                if args.replay and args.replay != "golden":
                    # a predictions file used to be SILENTLY ignored:
                    # every case ran live (billed model calls) and the
                    # entry was then labeled mode='replay'
                    sys.exit("tender_extract replays only 'golden' (the "
                             "self-test) — a predictions file is not "
                             "supported; omit --replay for a live run")
                tender_cases = load_tender_cases()
                mode = ("self-test" if args.replay == "golden"
                        else f"live {args.model} pack "
                             f"v{args.prompt_version}")
                print(f"tender_extract ({mode}), "
                      f"{len(tender_cases)} cases")
                per_case, scores = run_tender_extract(
                    session, tender_cases, args.model,
                    args.prompt_version, args.replay)
            prev = previous_run(session, args.task, args.model)
            pv = session.execute(
                select(PromptVersion).where(
                    PromptVersion.task == args.task,
                    PromptVersion.model == args.model,
                    PromptVersion.version == args.prompt_version)
            ).scalars().first()
            run = EvalRun(task=args.task, model=args.model,
                          prompt_version_id=pv.id if pv else None,
                          git_sha=_git_sha(), scores=scores,
                          per_case=per_case, case_count=len(tender_cases))
            session.add(run)
            session.commit()
            print_scores(args.task, scores,
                         prev.scores if prev else None)
            outcome = update_scores_json(
                args.task, args.model, args.prompt_version, run.id, scores,
                mode=("self-test" if args.replay == "golden"
                      else "replay" if args.replay else "live"))
            print(f"\neval_run {run.id} written "
                  f"({len(tender_cases)} cases), scores.json {outcome}")
            return

        cases = load_cases(session)
        if args.task == "match":
            if args.replay:
                sys.exit("match has no replay mode — the engine runs live")
            print(f"live matching over golden positions, {len(cases)} cases")
            per_case, scores = live_match_and_grade(session, cases)
        elif args.task == "draft":
            if args.replay:
                sys.exit("draft has no replay mode — drafts are graded live")
            print(f"live drafting: {args.model} pack v{args.prompt_version}")
            per_case = live_draft_predictions(
                session, cases, args.model, args.prompt_version)
            from evals.draft_eval import aggregate_drafts
            scores = aggregate_drafts(per_case)
        else:
            if args.replay:
                predictions = get_predictions(cases, args.replay)
            elif args.task == "extract":
                print(f"live extraction: {args.model} "
                      f"pack v{args.prompt_version}, {len(cases)} cases")
                predictions = live_extract_predictions(
                    session, cases, args.model, args.prompt_version)
            else:
                print(f"live gap engine over golden positions, "
                      f"{len(cases)} cases")
                predictions = live_gap_predictions(session, cases)

            per_case = {}
            for case in cases:
                pred = predictions[case.name]
                if args.task == "extract":
                    per_case[case.name] = grade_extract_case(
                        pred, case.ground_truth)
                else:
                    per_case[case.name] = grade_gaps_case(
                        pred, case.ground_truth)

            scores = (aggregate(per_case) if args.task == "extract"
                      else aggregate_gaps(per_case))

        prev = previous_run(session, args.task, args.model)
        pv = session.execute(
            select(PromptVersion).where(
                PromptVersion.task == args.task,
                PromptVersion.model == args.model,
                PromptVersion.version == args.prompt_version)
        ).scalars().first()

        run = EvalRun(
            task=args.task, model=args.model,
            prompt_version_id=pv.id if pv else None,
            git_sha=_git_sha(), scores=scores, per_case=per_case,
            case_count=len(cases),
        )
        session.add(run)
        session.commit()

        print_scores(args.task, scores, prev.scores if prev else None)
        outcome = update_scores_json(
            args.task, args.model, args.prompt_version, run.id, scores,
            mode=("self-test" if args.replay == "golden"
                  else "replay" if args.replay else "live"))
        print(f"\neval_run {run.id} written ({len(cases)} cases), "
              f"scores.json {outcome}")
    finally:
        session.close()


if __name__ == "__main__":
    main()

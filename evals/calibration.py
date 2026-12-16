"""Calibration report — is claimed confidence honest?

Reads the per-field detail rows a grading run produced (eval_run.per_case)
and buckets them by claimed confidence vs. actual correctness. The product
promise "prefer flagging over guessing" is only real if a claimed 0.9 is
right ~90% of the time — this report is where that gets checked, and it is
reported SEPARATELY from accuracy, never blended (ratified 2026-07-18).

Phasing (agreed): per-field calibration needs >=50 labeled instances per
field; below that the report prints bucket counts but recommends ONE global
conservative threshold. The brief's 0.85 is a placeholder, not a spec.

    python -m evals.calibration                    # latest extract eval_run
    python -m evals.calibration --run <eval_run_id>
"""

import argparse
import sys
import uuid

from sqlalchemy import select

from app.db import SessionLocal
from app.models import EvalRun

MIN_INSTANCES_PER_FIELD = 50
TARGET_ACCURACY = 0.95
BUCKETS = ((0.0, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9),
           (0.9, 1.01))


def collect_records(per_case: dict) -> list[dict]:
    """Flatten detail rows that carry a confidence claim."""
    records = []
    for case_name, result in per_case.items():
        records.extend(
            {"case": case_name, **d}
            for d in result.get("details", [])
            if d.get("confidence") is not None
        )
    return records


def bucket_table(records: list[dict]) -> list[dict]:
    rows = []
    for lo, hi in BUCKETS:
        hits = [r for r in records if lo <= r["confidence"] < hi]
        correct = sum(r["correct"] for r in hits)
        rows.append({
            "bucket": f"[{lo:.1f}, {min(hi, 1.0):.1f}]",
            "claimed_midpoint": round((lo + min(hi, 1.0)) / 2, 2),
            "n": len(hits),
            "accuracy": round(correct / len(hits), 4) if hits else None,
        })
    return rows


def global_threshold(records: list[dict]) -> float | None:
    """Lowest threshold t where accuracy of fields claimed >= t reaches the
    target — conservative: if none qualifies, everything gets flagged."""
    for t in (0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95):
        above = [r for r in records if r["confidence"] >= t]
        if above and sum(r["correct"] for r in above) / len(above) >= TARGET_ACCURACY:
            return t
    return None


def field_counts(records: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in records:
        counts[r["field"]] = counts.get(r["field"], 0) + 1
    return counts


def report(per_case: dict) -> dict:
    records = collect_records(per_case)
    if not records:
        return {"records": 0}
    counts = field_counts(records)
    sparse = {f: n for f, n in counts.items() if n < MIN_INSTANCES_PER_FIELD}
    return {
        "records": len(records),
        "buckets": bucket_table(records),
        "per_field_counts": counts,
        "sparse_fields": sparse,
        "mode": ("global" if sparse else "per-field-possible"),
        "recommended_global_threshold": global_threshold(records),
    }


def print_report(rep: dict):
    if not rep.get("records"):
        print("no confidence claims in this run — nothing to calibrate\n"
              "(replay-golden runs carry no confidences; real extractor "
              "output from Session 2 will)")
        return
    print(f"\ncalibration over {rep['records']} confidence claims")
    print(f"{'claimed':<14}{'n':>6}{'actual accuracy':>18}")
    for row in rep["buckets"]:
        acc = f"{row['accuracy']:.0%}" if row["accuracy"] is not None else "-"
        print(f"{row['bucket']:<14}{row['n']:>6}{acc:>18}")
    if rep["sparse_fields"]:
        print(f"\nfields below {MIN_INSTANCES_PER_FIELD} instances: "
              + ", ".join(f"{f} ({n})"
                          for f, n in sorted(rep["sparse_fields"].items())))
        print("=> ONE global conservative threshold (per-field calibration "
              "is statistically empty at this size)")
    t = rep["recommended_global_threshold"]
    if t is None:
        print(f"recommended global threshold: NONE reaches "
              f"{TARGET_ACCURACY:.0%} — flag everything")
    else:
        print(f"recommended global threshold: {t}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="evals.calibration")
    ap.add_argument("--run", help="eval_run id (default: latest extract run)")
    args = ap.parse_args(argv)

    session = SessionLocal()
    try:
        if args.run:
            row = session.get(EvalRun, uuid.UUID(args.run))
            if row is None:
                sys.exit(f"no eval_run {args.run}")
        else:
            row = session.execute(
                select(EvalRun).where(EvalRun.task == "extract")
                .order_by(EvalRun.created_at.desc()).limit(1)
            ).scalars().first()
            if row is None:
                sys.exit("no extract eval_run rows yet")
        print(f"eval_run {row.id} (model {row.model}, "
              f"{row.case_count} cases)")
        print_report(report(row.per_case))
    finally:
        session.close()


if __name__ == "__main__":
    main()

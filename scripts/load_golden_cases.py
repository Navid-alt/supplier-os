"""Load evals/golden_cases/*/case.json into golden_case rows. Idempotent
and a SYNC: upserts by case name (the directory name) and removes rows
whose directory is gone. ref_date is folded into the stored ground_truth
so the grader needs only the row."""

import json
import pathlib

from sqlalchemy import select

from app.db import SessionLocal
from app.models import GoldenCase

CASES_DIR = pathlib.Path(__file__).resolve().parent.parent / "evals" / "golden_cases"


def _source_uri(case_dir: pathlib.Path) -> str:
    root = CASES_DIR.parent.parent
    for candidate in ("input.txt", "input.xlsx", "input.pdf", "input.jpg"):
        if (case_dir / candidate).exists():
            return (case_dir / candidate).relative_to(root).as_posix()
    return case_dir.relative_to(root).as_posix() + "/ARTIFACT-PENDING"


def load():
    session = SessionLocal()
    loaded = pending = 0
    names: set = set()
    try:
        for case_dir in sorted(p for p in CASES_DIR.iterdir() if p.is_dir()):
            names.add(case_dir.name)
            spec = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
            ground_truth = dict(spec["ground_truth"])
            ground_truth["ref_date"] = spec["ref_date"]
            uri = _source_uri(case_dir)
            pending += uri.endswith("ARTIFACT-PENDING")

            row = session.execute(
                select(GoldenCase).where(GoldenCase.name == case_dir.name)
            ).scalars().first()
            if row is None:
                row = GoldenCase(name=case_dir.name)
                session.add(row)
            row.input_kind = spec["input_kind"]
            row.source_uri = uri
            row.ground_truth = ground_truth
            row.tags = spec.get("tags")
            row.origin = "synthetic"
            loaded += 1
        # SYNC, not just upsert: evals.run grades every golden_case row,
        # and the engine tasks read only ground_truth — a renamed or
        # removed case directory left its old row behind and silently
        # shifted the denominator of a committed score. golden_case has
        # no FKs and no append-only rule.
        stale = session.execute(select(GoldenCase).where(
            GoldenCase.name.not_in(names))).scalars().all()
        for row in stale:
            session.delete(row)
        session.commit()
        print(f"golden cases loaded: {loaded} "
              f"({pending} with real-world artifact pending), "
              f"{len(stale)} stale removed")
    finally:
        session.close()


if __name__ == "__main__":
    load()

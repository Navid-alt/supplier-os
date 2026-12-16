"""Run follow-up touches whose day has come, synchronously.

The operator's re-arm for touches the queue never ran (a queue outage at
quote send stamps 'nicht eingeplant' on the rows; the inbox worklist
shows them as overdue) — and, with --as-of, the demo's fast-forward
through the D3/D5/D12/D20 chain without waiting three weeks.

  python -m scripts.followups_run                        # all due touches
  python -m scripts.followups_run --inquiry <uuid>       # one inquiry
  python -m scripts.followups_run --as-of 2026-10-20     # that day = today
  python -m scripts.followups_run --dry-run

Every touch goes through the SAME job the scheduler runs
(draft_followup_job): customer touches become drafts awaiting a human's
approval — nothing is sent to a customer from here — and internal touches
become in-app items (plus the staff mail when SMTP is configured,
at-most-once via the 'sending' claim)."""

import argparse
import sys
import uuid
from datetime import date, datetime, time, timezone

from sqlalchemy import select

from app.db import SessionLocal
from app.models import FollowUp, Quote
from app.time_utils import VIENNA
from app.workers.followup import draft_followup_job


def due_touches(session, as_of: datetime, inquiry_id=None) -> list:
    query = (select(FollowUp, Quote.inquiry_id)
             .join(Quote, Quote.id == FollowUp.quote_id)
             .where(FollowUp.status == "scheduled",
                    FollowUp.due_at <= as_of)
             .order_by(FollowUp.due_at, FollowUp.touch_no))
    if inquiry_id is not None:
        query = query.where(Quote.inquiry_id == inquiry_id)
    return session.execute(query).all()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--inquiry", type=uuid.UUID)
    parser.add_argument("--as-of", type=date.fromisoformat,
                        help="treat the END of this day (Vienna) as now")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    as_of = (datetime.combine(args.as_of, time(23, 59, 59), VIENNA)
             if args.as_of else datetime.now(timezone.utc))

    session = SessionLocal()
    try:
        rows = due_touches(session, as_of, args.inquiry)
    finally:
        session.close()
    if not rows:
        print("keine fälligen Kontakte")
        return 0
    failures = 0
    for followup, inquiry_id in rows:
        label = (f"{inquiry_id} Kontakt {followup.touch_no} "
                 f"({followup.kind}, fällig "
                 f"{followup.due_at.astimezone(VIENNA):%d.%m.%Y})")
        if args.dry_run:
            print(f"würde ausführen: {label}")
            continue
        try:
            print(f"{label}: {draft_followup_job(str(followup.id))}")
        except Exception as exc:     # per-touch containment, reported
            failures += 1
            print(f"{label}: FEHLER {type(exc).__name__}: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

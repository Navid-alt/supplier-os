"""Manual tender-radar poll (dev/demo). Sources default to the configured
list; override for a one-off:

    python -m scripts.tender_poll                      # configured sources
    python -m scripts.tender_poll --source ted --since 2026-07-01
    python -m scripts.tender_poll --reparse-deadlines [--source ted]
"""

import argparse
from datetime import date

from app.tenders.poll import poll

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", action="append",
                    choices=["ted", "doee", "kerndaten", "at_eforms"],
                    help="repeatable; default: settings.tender_sources "
                         "(with --reparse-deadlines: every source)")
    ap.add_argument("--since", type=date.fromisoformat,
                    help="window start (default: poll_days_back)")
    ap.add_argument("--kerndaten-cap", type=int,
                    help="per-KDQ fetch cap override (backfill runs: the "
                         "big AT archives hold 165k+ historical records)")
    ap.add_argument("--reparse-awards", action="store_true",
                    help="extract awards for stored relevant result "
                         "notices from their archived payloads")
    ap.add_argument("--rescore", action="store_true",
                    help="re-score ALL stored notices against the "
                         "current dictionaries/config (run before "
                         "--reparse-awards after a scoring change)")
    ap.add_argument("--heal-columns", action="store_true",
                    help="fill NULL legal_basis/source_url from the "
                         "archived payloads (T1 dropped both at ingest)")
    ap.add_argument("--reparse-deadlines", action="store_true",
                    help="re-derive deadline + deadline_kind from the "
                         "archived payloads (BT-1311 backfill), then "
                         "re-assess every open procedure")
    args = ap.parse_args()
    if args.reparse_deadlines:
        from app.tenders.poll import reparse_deadlines
        result = reparse_deadlines(args.source)
        print(f"deadlines: {result['changed']} changed, "
              f"{result['unchanged']} unchanged, {result['failed']} "
              f"failed, {result['no_archive']} without archive, "
              f"{result['unparseable']} unparseable markers, "
              f"{result['by_design']} DOEE rows left as published")
        for source, numbers in sorted(result["per_source"].items()):
            print(f"  {source}: {numbers}")
        print(f"procedures: {result['procedures']}")
        raise SystemExit(1 if result["failed"] else 0)
    if args.rescore:
        from app.tenders.poll import rescore
        print(f"rescore: {rescore()}")
        raise SystemExit(0)
    if args.heal_columns:
        from app.tenders.poll import heal_columns
        print(f"columns healed: {heal_columns()}")
        raise SystemExit(0)
    if args.reparse_awards:
        from app.tenders.poll import reparse_awards
        print(f"awards reparsed: {reparse_awards()}")
        raise SystemExit(0)
    stats = poll(sources=args.source, since=args.since,
                 kerndaten_cap=args.kerndaten_cap)
    if not stats:
        print("tender radar dormant: no sources configured or given "
              "(set TENDER_SOURCES or pass --source)")
    for source, numbers in stats.items():
        if "error" in numbers:
            print(f"{source}: ERROR {numbers['error']}")
            continue
        print(f"{source}: {numbers['fetched']} fetched, "
              f"{numbers['created']} new, "
              f"{numbers['relevant_new']} relevant, "
              f"{numbers['awards_new']} awards")

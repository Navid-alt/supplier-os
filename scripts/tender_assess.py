"""Criteria harvest + go/no-go assessment for relevant competitions.

    python -m scripts.tender_assess                # harvest + assess
    python -m scripts.tender_assess --limit 500
    python -m scripts.tender_assess --reassess     # re-run verdicts only
                                                   # (profile changed)
    python -m scripts.tender_assess --reminders    # bid-arc reminders
"""

import argparse

from sqlalchemy import select

from app.db import SessionLocal

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--reassess", action="store_true",
                    help="re-evaluate every open procedure against today "
                         "(deadline, verdict, expiry) without a new "
                         "criteria run — the daily chain's stage")
    ap.add_argument("--reminders", action="store_true",
                    help="emit the due deadline reminders of the bid arc "
                         "(events only, never mail)")
    ap.add_argument("--refresh", action="store_true",
                    help="re-harvest notices whose only criteria are "
                         "none-found markers but which have an eForms "
                         "XML now (post-backfill)")
    ap.add_argument("--llm", action="store_true",
                    help="split stored prose criteria blocks into "
                         "per-criterion rows via the eval-gated "
                         "tender_extract task")
    ap.add_argument("--llm-docs", action="store_true",
                    help="extract criteria from downloaded PDF "
                         "Vergabeunterlagen (T5a document tier) via "
                         "the eval-gated tender_extract task")
    ap.add_argument("--evidence", action="store_true",
                    help="match criteria against the evidence library "
                         "(T5) and refresh verdicts with coverage")
    ap.add_argument("--report", metavar="PROCEDURE_ID",
                    help="print the Fehlende-Nachweise-Liste of one "
                         "procedure")
    ap.add_argument("--pdf", metavar="PATH",
                    help="with --report: also write the German PDF")
    args = ap.parse_args()

    session = SessionLocal()
    try:
        if args.reassess:
            # the daily chain's own stage: every OPEN procedure against
            # today — deadline (newest publication, every lot), verdict
            # WITH the stored evidence coverage (recomputing without it
            # erased every Nachweis flag), expiry. Events only on change.
            from app.tenders.assess import reassess_open
            stats = reassess_open(session, limit=args.limit)
            session.commit()
            print(f"reassess: {stats}")
        elif args.reminders:
            from app.tenders.reminders import emit_reminders
            stats = emit_reminders(session)
            session.commit()
            print(f"reminders: {stats}")
        elif args.refresh:
            from app.models import TenderCriterion, TenderNotice
            from app.tenders.assess import harvest_notice_criteria
            from app.tenders.profile import load_profile
            marked = select(TenderCriterion.notice_id).where(
                TenderCriterion.code == "none-found").distinct()
            substantive = select(TenderCriterion.notice_id).where(
                TenderCriterion.code.is_distinct_from("none-found")
            ).distinct()
            notices = session.execute(select(TenderNotice).where(
                TenderNotice.id.in_(marked),
                TenderNotice.id.not_in(substantive),
                TenderNotice.eforms_ref.is_not(None),
            ).limit(args.limit)).scalars().all()
            profile = load_profile()
            done = failed = 0
            for notice in notices:
                try:
                    with session.begin_nested():
                        harvest_notice_criteria(session, notice, profile)
                    done += 1
                except Exception as exc:
                    failed += 1
                    print(f"refresh: {notice.source_notice_id} "
                          f"failed: {exc}")
            session.commit()
            print(f"refresh: {done} re-harvested, {failed} failed")
        elif args.llm:
            from app.tenders.assess import run_llm_criteria
            stats = run_llm_criteria(session, limit=args.limit)
            session.commit()
            print(f"assess-llm: {stats}")
        elif args.llm_docs:
            from app.tenders.assess import run_llm_criteria_docs
            stats = run_llm_criteria_docs(session, limit=args.limit)
            session.commit()
            print(f"assess-docs: {stats}")
        elif args.evidence:
            from datetime import datetime, timezone

            from app.models import TenderProcedure
            from app.tenders.assess import ACTOR
            from app.tenders.evidence import match_procedure
            from app.tenders.gonogo import assess_procedure
            from app.tenders.procedure import record_event
            from app.tenders.profile import load_profile
            profile = load_profile()
            procedures = session.execute(select(TenderProcedure).where(
                TenderProcedure.status.in_(
                    ("assessed", "docs_pending", "decided_bid")),
            ).order_by(TenderProcedure.created_at, TenderProcedure.id)
                .limit(args.limit)).scalars().all()
            done = failed = 0
            for procedure in procedures:
                try:
                    with session.begin_nested():
                        coverage = match_procedure(
                            session, procedure, profile)
                        verdict = assess_procedure(
                            session, procedure, profile, coverage)
                        procedure.verdict = verdict.verdict
                        procedure.verdict_reasons = verdict.reasons
                        procedure.assessed_at = datetime.now(
                            timezone.utc)
                        record_event(
                            session, procedure, ACTOR, "evidence_run",
                            {"gedeckt": coverage.gedeckt,
                             "beschaffbar": coverage.beschaffbar,
                             "fehlt": coverage.fehlt,
                             "unklar": coverage.unklar,
                             "verdict": verdict.verdict})
                    done += 1
                except Exception as exc:
                    failed += 1
                    print(f"evidence: {procedure.procedure_key} "
                          f"failed: {exc}")
            session.commit()
            print(f"evidence: {done} procedures matched, "
                  f"{failed} failed")
        elif args.report:
            import uuid as uuid_module

            from app.models import TenderProcedure
            from app.tenders.missing import missing_proof, report_lines, report_pdf
            procedure = session.get(
                TenderProcedure, uuid_module.UUID(args.report))
            if procedure is None:
                raise SystemExit(f"unbekanntes Verfahren: {args.report}")
            report = missing_proof(session, procedure)
            if report is None:
                raise SystemExit("noch kein Abgleichslauf — erst "
                                 "--evidence ausführen")
            print("\n".join(report_lines(report)))
            if args.pdf:
                report_pdf(report, args.pdf)
                print(f"PDF: {args.pdf}")
        else:
            from app.tenders.assess import run_criteria
            stats = run_criteria(session, limit=args.limit)
            session.commit()
            print(f"assess: {stats}")
    finally:
        session.close()

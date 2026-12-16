"""Bid-package assembly for a decided procedure (T6).

    python -m scripts.tender_package <procedure-id>            # assemble
    python -m scripts.tender_package <procedure-id> --priced-lv
    python -m scripts.tender_package <procedure-id> --checklist out.pdf
    python -m scripts.tender_package <procedure-id> \
        --answer "Wie stellen Sie die Liefertermine sicher?" \
        --fakt "Zentrallager mit 4.500 Artikeln" --fakt "..."

Assembly moves the procedure decided_bid -> package_draft (worker edge)
and re-assembles idempotently. package_ready / submitted stay HUMAN
edges via the API — this CLI never takes them.

--answer drafts ONE answer to a buyer question via the qualified
tender_draft pack (answer mode) into 50_Antworten/ — a DRAFT for human
review, never sent anywhere; the model may only use the --fakt lines.
It does not assemble; on a signed-off package it withdraws the sign-off
first (the package is about to change)."""

import argparse
import uuid as uuid_module

from sqlalchemy import select

from app.db import SessionLocal
from app.models import TenderCriterion, TenderDocument, TenderPosition, TenderProcedure

# top level: the --draft branch needs it without --priced-lv, where the
# old inline import left it undefined (NameError on every plain --draft)
from app.tenders.profile import load_profile, profile_for


def run_answer(session, procedure, frage: str, fakten: list[str]) -> None:
    from app.llm import LlmCallFailed, LlmNotConfigured
    from app.tenders.answers import AnswerRefused, draft_answer
    from app.tenders.llm_draft import DraftInvalid
    try:
        record = draft_answer(session, procedure, frage, fakten,
                              "worker:tender_package")
    except AnswerRefused as exc:
        raise SystemExit(exc.message) from exc
    except LlmNotConfigured as exc:
        raise SystemExit(f"LLM nicht konfiguriert: {exc}") from exc
    except (DraftInvalid, LlmCallFailed) as exc:
        raise SystemExit(f"Entwurf fehlgeschlagen (erneut versuchen): "
                         f"{exc}") from exc
    print(f"Antwort-Entwurf: 50_Antworten/{record['datei']} "
          f"(ENTWURF — prüfen, anpassen, freigeben; nichts wird "
          f"versendet)")
    for hint in record["hinweise"]:
        print(f"  ⚠ {hint}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("procedure_id")
    ap.add_argument("--priced-lv", action="store_true",
                    help="price matched positions and write the X84 + "
                         "Preisblatt into the package")
    ap.add_argument("--document", metavar="DOC_ID",
                    help="with --priced-lv: which LV document to build "
                         "the X84 from (required when several exist)")
    ap.add_argument("--draft", action="store_true",
                    help="draft the Begleitschreiben via the eval-"
                         "gated tender_draft task (operator-triggered "
                         "LLM; the file is a DRAFT for human editing)")
    ap.add_argument("--checklist", metavar="PATH",
                    help="also write the checklist PDF to PATH")
    ap.add_argument("--answer", metavar="FRAGE",
                    help="draft an answer to this buyer question (answer "
                         "mode of the tender_draft pack; DRAFT only, no "
                         "assembly)")
    ap.add_argument("--fakt", action="append", default=[],
                    help="with --answer: one fact the answer may use "
                         "(repeatable) — nothing else may be claimed")
    args = ap.parse_args()
    if args.answer is None and args.fakt:
        ap.error("--fakt gehört zu --answer")
    if args.answer is not None and (args.priced_lv or args.draft
                                    or args.checklist or args.document):
        ap.error("--answer entwirft nur die Antwort — Paketbau "
                 "(--priced-lv/--draft/--checklist) separat ausführen")

    session = SessionLocal()
    try:
        procedure = session.get(TenderProcedure,
                                uuid_module.UUID(args.procedure_id))
        if procedure is None:
            raise SystemExit(f"unbekanntes Verfahren: "
                             f"{args.procedure_id}")
        if procedure.status not in ("decided_bid", "package_draft",
                                    "package_ready"):
            raise SystemExit(
                f"Verfahren ist '{procedure.status}' — Paketbau setzt "
                f"die Bieten-Entscheidung voraus (decided_bid)")
        if args.answer is not None:
            run_answer(session, procedure, args.answer, args.fakt)
            raise SystemExit(0)

        from app.tenders.procedure import P, record_event, transition
        if procedure.status == "package_ready":
            # re-assembly INVALIDATES the human sign-off — the manifest
            # the human approved is about to be rewritten (review find:
            # the gate must be structural, not advisory)
            transition(session, procedure, P.PACKAGE_DRAFT,
                       "worker:tender_package",
                       {"reason": "Neuzusammenstellung — Freigabe "
                                  "erlischt"})
            # COMMITTED before the approved folder is touched. transition
            # only flushes; the first commit used to come after assembly
            # and the LLM draft, so any failure in between (429,
            # DraftInvalid, a copy error) left package_ready standing
            # over a rebuilt directory. Fail closed: a fresh sign-off.
            session.commit()

        x84_payloads: dict = {}
        price_table = None
        priced = None
        extra_todos: list = []
        if args.priced_lv:
            import pathlib
            import tempfile

            from app import rawstore
            from app.tenders.x84 import (
                count_text_complements,
                price_positions,
                price_table_xlsx,
                write_x84,
            )
            positions = session.execute(select(TenderPosition)
                .join(TenderCriterion, TenderCriterion.notice_id ==
                      TenderPosition.notice_id)
                .where(TenderCriterion.procedure_id == procedure.id)
                .distinct().order_by(TenderPosition.created_at)
            ).scalars().all()
            if not positions:
                print("keine LV-Positionen — Preisblatt übersprungen")
            else:
                all_docs = sorted({str(p.document_id) for p in positions})
                selected = all_docs
                if args.document:
                    selected = [d for d in all_docs if d == args.document]
                    if not selected:
                        raise SystemExit(f"Dokument {args.document} "
                                         f"trägt keine Positionen")
                    rest = [d for d in all_docs if d != args.document]
                    if rest:
                        extra_todos.append(
                            f"X84 nur für Dokument {args.document} — ohne "
                            f"X84: {', '.join(rest)}")
                priced = price_positions(session, positions)
                profile = profile_for(session, procedure, load_profile())
                bidder = {"name": profile.get("company_name"),
                          "street": profile.get("street"),
                          "pcode": profile.get("pcode"),
                          "city": profile.get("city")}
                # One X84 PER LV document, all from this pass: pricing is
                # per document (no rn collision across Lose), and the
                # package folder is rebuilt on every pass — building them
                # one --document run at a time erased each previous X84.
                for document_id in selected:
                    doc_positions = [p for p in positions
                                     if str(p.document_id) == document_id]
                    source = session.get(TenderDocument,
                                         doc_positions[0].document_id)
                    source_path = (rawstore.resolve(source.local_path)
                                   if source else None)
                    payload = (source_path.read_bytes()
                               if source_path is not None
                               and source_path.exists() else None)
                    if payload is None or source.fmt != "gaeb-xml":
                        extra_todos.append(
                            f"Dokument {document_id[:8]}: kein GAEB-XML-"
                            f"Original — nur Preisblatt-Tabelle, X84 im "
                            f"AVA-Programm erstellen")
                        continue
                    try:
                        x84_payloads[document_id] = write_x84(
                            payload, price_positions(session, doc_positions),
                            bidder)
                    except ValueError as exc:
                        # 83Z Zeitvertrag, X81/X82 sources: honest to-do,
                        # never a crashed run or a schema-invalid file
                        extra_todos.append(
                            f"Dokument {document_id[:8]}: X84 nicht "
                            f"erzeugt — {exc}; Angebot im AVA-Programm "
                            f"erstellen")
                        continue
                    complements = count_text_complements(payload)
                    if complements:
                        extra_todos.append(
                            f"Dokument {document_id[:8]}: {complements} "
                            f"Bietertextergänzung(en) im LV — im AVA-"
                            f"Programm ausfüllen (nicht im X84 enthalten)")
                table = pathlib.Path(tempfile.gettempdir()) / \
                    f"Preisblatt_{procedure.id}.xlsx"
                price_table_xlsx(priced, positions, str(table))
                price_table = table
                with_price = sum(1 for p in priced
                                 if p.unit_price is not None)
                print(f"bepreist: {with_price}/{len(priced)} Positionen")
                # floor/discount alerts must reach the sign-off gate,
                # not die in a dataclass (review find)
                for p in priced:
                    for alert in p.alerts or []:
                        # The to-do lands in the package MANIFEST and the
                        # checklist PDF — files that sit in the folder the
                        # operator uploads from. Dumping the raw alert
                        # dict put our COST PRICE and margin in there.
                        # Name the alarm and the position; the figures
                        # stay in applied_rules, which never leaves the DB.
                        detail = {
                            "margin_floor": "Marge unter der Untergrenze",
                            "discount_anomaly": "Rabatt über der "
                                                "Warnschwelle",
                            "rule_not_evaluated": "Preisregel nicht "
                                                  "angewendet",
                        }.get(alert["kind"], alert["kind"])
                        extra_todos.append(
                            f"Preisalarm Pos {p.rn}: {detail} — "
                            f"Preis vor Abgabe prüfen")

        from app.tenders.package import PACKAGE_ROOT, assemble_package, checklist_pdf
        manifest = assemble_package(session, procedure,
                                    x84_payloads=x84_payloads,
                                    price_table=price_table,
                                    extra_todos=extra_todos)
        record_event(session, procedure, "worker:tender_package",
                     "package_assembled",
                     {"files": len(manifest["files"]),
                      "gaps": len(manifest["gaps"]),
                      "todos": len(manifest["todos"])})
        if args.draft:
            from app.tenders.llm_draft import draft_tender_text
            # the shape the tender_draft pack was QUALIFIED on: document
            # labels, not our folder paths and file ids (the letter goes
            # to the buyer), and the position counts, not a constant None
            context = {
                "verfahren": procedure.title,
                "auftraggeber": procedure.buyer_name,
                "frist": (procedure.deadline.date().isoformat()
                          if procedure.deadline else None),
                "firma": profile_for(session, procedure,
                                     load_profile()).get("company_name"),
                "positionen": ({"anzahl": len(priced),
                                "bepreist": sum(1 for p in priced
                                                if p.unit_price is not None)}
                               if priced else None),
                "anlagen": manifest.get("anlagen", []),
            }
            from app.tenders.llm_draft import DraftInvalid
            try:
                draft = draft_tender_text(session, context)
            except DraftInvalid:
                session.commit()  # the failed llm_call row stays visible
                raise
            session.commit()      # llm_call observability
            target = PACKAGE_ROOT / str(procedure.id) / \
                "40_Begleitschreiben.md"
            target.write_text(
                f"<!-- ENTWURF ({draft.betreff}) — prüfen, anpassen, "
                f"freigeben -->\n\n{draft.text}\n",
                encoding="utf-8", newline="\n")
            print(f"Begleitschreiben-Entwurf: {target}")
        if procedure.status == "decided_bid":
            transition(session, procedure, P.PACKAGE_DRAFT,
                       "worker:tender_package",
                       {"gaps": len(manifest["gaps"])})
        session.commit()
        print(f"Paket: {len(manifest['files'])} Dateien · "
              f"{len(manifest['gaps'])} Lücken · "
              f"{len(manifest['todos'])} offene Punkte · "
              f"Zeitplan: {manifest['zeitplan'].get('status')}")
        for gap in manifest["gaps"][:8]:
            print(f"  ✗ {gap}")
        if args.checklist:
            checklist_pdf(manifest, args.checklist)
            print(f"Checkliste: {args.checklist}")
    finally:
        session.close()

"""DSGVO redaction CLI (S7d).

    python -m scripts.redact --scrub              # retention pass now
    python -m scripts.redact --purge <inquiry-id> # Art. 17 for one
                                                  # inquiry, immediately
    python -m scripts.redact --contact <e-mail>   # Art. 17 for a contact
                                                  # person: their inquiries,
                                                  # the customer_contact
                                                  # row, shadow lines

The weekly chain (scripts.start_redaction_chain) runs --scrub
automatically; this CLI is for the Art.-17 case and for the first
manual run."""

import argparse
import sys
import uuid as uuid_module

from app.db import SessionLocal


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scripts.redact")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--scrub", action="store_true")
    group.add_argument("--purge", metavar="INQUIRY_ID")
    group.add_argument("--contact", metavar="EMAIL")
    args = ap.parse_args(argv)

    session = SessionLocal()
    try:
        if args.scrub:
            from app.redaction import retention_scrub
            stats = retention_scrub(session)
            session.commit()
            print(f"Retention-Scrub: {stats}")
        elif args.purge:
            from app.redaction import purge_inquiry
            stats = purge_inquiry(
                session, uuid_module.UUID(args.purge))
            session.commit()
            print(f"Art.-17-Purge {args.purge}: {stats}")
        else:
            from app.redaction import purge_contact
            try:
                stats = purge_contact(session, args.contact)
            except ValueError as exc:
                print(f"FEHLER: {exc}", file=sys.stderr)
                return 2
            session.commit()
            found = (stats["inquiries"] or stats["contacts"]
                     or stats["shadow_lines"] or stats["other_inquiries"])
            if not found:
                print(f"Art.-17-Purge {args.contact}: keine Daten zu "
                      f"dieser Adresse gefunden (Schreibweise prüfen)")
                return 0
            print(f"Art.-17-Purge {args.contact}: {stats['inquiries']} "
                  f"Anfrage(n) gelöscht, {stats['contacts']} Kontakt(e) "
                  f"entfernt, {stats['shadow_lines']} Schattenzeile(n) "
                  f"geschwärzt")
            for inquiry_id in stats["other_inquiries"]:
                print(f"  ! Nachricht dieser Adresse in fremdem Vorgang "
                      f"{inquiry_id} — einzeln prüfen (--purge löscht den "
                      f"ganzen Vorgang)")
            print("Außerhalb des Systems selbst löschen: ERP-Stammdaten "
                  "(sonst bringt der nächste Kundenimport den Kontakt "
                  "zurück), Postfach, Exporte.")
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

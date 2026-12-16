"""Evidence library CLI (T5) — operator entry path alongside the UI
page.

    python -m scripts.evidence add --kind zertifikat --title "ISO 9001" \
        --issuer "TÜV Süd" --valid-until 2027-03-14 \
        --issued 2024-03-14 --file evidence/iso9001.pdf
    python -m scripts.evidence add --kind versicherung \
        --title "Betriebshaftpflicht" --attr deckung_eur=5000000
    python -m scripts.evidence add --kind referenz \
        --title "Stadtwerke X 2023" --attr families=absperrklappe \
        --attr dn_max=300 --attr pn=16 --attr domain=wasser \
        --contact "Frau Y"
    python -m scripts.evidence list [--kind K] [--all] [--soon-days N]
    python -m scripts.evidence replace <id> ...   # renewal: NEW row,
                                                  # old stays as history

'list' shows each row's validity status (gültig / läuft bald ab /
abgelaufen / noch nicht gültig / ersetzt), most urgent first; the
'bald' window defaults to EVIDENCE_EXPIRY_WARN_DAYS.
"""

import argparse
import uuid as uuid_module
from datetime import datetime, timezone

from app.db import SessionLocal
from app.models import EVIDENCE_KINDS, EvidenceItem


def _parse_date(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


# typed attribute keys — a mistyped value must die HERE at the CLI,
# never poison a match run (review find: untyped attrs crashed or
# silently disabled comparisons). Numeric keys accept German notation
# ('5.000.000' -> 5000000).
_INT_KEYS = ("deckung_eur", "dn_max", "pn_max", "value_eur",
             "lead_days", "year", "employees")
_INT_LIST_KEYS = ("pn",)
_FOLDED_LIST_KEYS = ("families",)


def _parse_int_de(raw, key):
    try:
        return int(raw.replace(".", "").replace(" ", ""))
    except ValueError as exc:
        raise SystemExit(f"--attr {key} braucht eine Zahl "
                         f"(auch '5.000.000'), nicht: {raw}") from exc


def _parse_attrs(pairs):
    from app.normalization import fold_text
    attrs = {}
    for pair in pairs or []:
        key, _, raw = pair.partition("=")
        if not key or not raw:
            raise SystemExit(f"--attr braucht key=value, nicht: {pair}")
        if key in _INT_KEYS:
            attrs[key] = _parse_int_de(raw, key)
        elif key in _INT_LIST_KEYS:
            attrs[key] = [_parse_int_de(v.strip(), key)
                          for v in raw.split(",")]
        elif key in _FOLDED_LIST_KEYS:
            attrs[key] = [fold_text(v.strip())
                          for v in raw.split(",") if v.strip()]
        elif "," in raw:
            attrs[key] = [v.strip() for v in raw.split(",") if v.strip()]
        else:
            attrs[key] = raw
    return attrs


def _add(session, args, replaces=None):
    item = EvidenceItem(
        kind=args.kind, title=args.title, issuer=args.issuer,
        attributes=_parse_attrs(args.attr),
        valid_from=_parse_date(args.valid_from),
        valid_until=_parse_date(args.valid_until),
        issued_at=_parse_date(args.issued),
        file_path=args.file, contact_person=args.contact,
        notes=args.notes, replaces=replaces)
    session.add(item)
    session.commit()
    print(f"angelegt: {item.id} [{item.kind}] {item.title}"
          + (f" (ersetzt {replaces})" if replaces else ""))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(prog="evidence")
    sub = ap.add_subparsers(dest="command", required=True)

    def _common(p):
        p.add_argument("--kind", required=True, choices=EVIDENCE_KINDS)
        p.add_argument("--title", required=True)
        p.add_argument("--issuer")
        p.add_argument("--attr", action="append",
                       help="key=value, mehrfach; Listen mit Komma")
        p.add_argument("--valid-from")
        p.add_argument("--valid-until")
        p.add_argument("--issued",
                       help="Ausstellungsdatum (Frischeprüfung)")
        p.add_argument("--file", help="Pfad unter evidence/ (lokal)")
        p.add_argument("--contact",
                       help="Ansprechpartner (Referenzen; DSGVO-"
                            "Redaktion greift)")
        p.add_argument("--notes")

    _common(sub.add_parser("add"))
    replace = sub.add_parser("replace")
    replace.add_argument("old_id")
    _common(replace)
    listing = sub.add_parser("list")
    listing.add_argument("--kind", choices=EVIDENCE_KINDS)
    listing.add_argument("--all", action="store_true",
                         help="auch ersetzte Einträge zeigen")
    listing.add_argument("--soon-days", type=int, default=None,
                         help="Vorwarnzeit in Tagen für 'läuft bald ab' "
                              "(Standard: EVIDENCE_EXPIRY_WARN_DAYS)")

    args = ap.parse_args()
    session = SessionLocal()
    try:
        if args.command == "add":
            _add(session, args)
        elif args.command == "replace":
            old = session.get(EvidenceItem,
                              uuid_module.UUID(args.old_id))
            if old is None:
                raise SystemExit(f"unbekannter Eintrag: {args.old_id}")
            _add(session, args, replaces=old.id)
        else:
            from app.tenders.evidence_status import library_overview
            overview = library_overview(session,
                                        soon_days=args.soon_days,
                                        include_replaced=args.all)
            shown = [e for e in overview["items"]
                     if not args.kind or e["kind"] == args.kind]
            for entry in shown:
                file_note = ("" if entry["file_present"] is not False
                             else " · DATEI FEHLT")
                print(f"{entry['id']} [{entry['kind']}] {entry['title']}"
                      f" — {entry['status'].upper()}: "
                      f"{entry['status_detail']}{file_note}")
            counts = {}
            for entry in shown:
                counts[entry["status"]] = counts.get(entry["status"], 0) + 1
            print(f"{len(shown)} Einträge"
                  + (" (" + ", ".join(f"{n} {s}" for s, n in counts.items())
                     + ")" if counts else "")
                  + f" · Vorwarnzeit {overview['soon_days']} Tage")
    finally:
        session.close()

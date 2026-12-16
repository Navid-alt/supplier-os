"""Customer master import — onboarding a pilot is this file, not code.

    python -m scripts.import_customers kunden.csv [--dry-run]

CSV (any of ; , tab — sniffed; utf-8/utf-8-sig/cp1252 — sniffed), one
row per customer, header names case-insensitive:

    name              Firmenname
    erp_customer_no   Kundennummer — the natural key (required)
    domains           company mail domains, separated by , or spaces
    contacts          known sender addresses, "a@b.at, Hans Muster
                      <h.muster@b.at>" (display names become the
                      contact's name); inside a ;-separated file use
                      commas or quote the cell — cells beyond the
                      header are reported, never silently dropped

Idempotent UPSERT on erp_customer_no: re-running the same file changes
nothing; a changed name is updated; domains and contacts are ADDED
(nothing is deleted — a pruning pass would be a separate, deliberate
decision). A contact person erased on request (python -m scripts.redact
--contact <e-mail>) comes back with the next import while the ERP export
still lists them: remove them there too. Flag-never-guess at the door:

  - freemail domains (gmx.at, web.de, gmail.com ...) are REFUSED as
    domains — they name a provider, not a company; list the exact
    addresses under contacts instead
  - internal (settings.internal_domains) domains/addresses are refused
  - a domain or contact already owned by ANOTHER customer is never
    moved silently: reported as a conflict, left where it is
One transaction for the whole file; --dry-run reports and rolls back.
"""

import argparse
import csv
import email.utils
import pathlib
import re
import sys
from dataclasses import dataclass, field

from sqlalchemy import func, select

from app.models import Customer, CustomerContact, CustomerDomain

_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
                        r"(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")
_EMAIL_RE = re.compile(r"^[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[^@\s<>\"',;]+$")
_HEADER_ALIASES = {
    "name": ("name", "firma", "firmenname", "kunde", "kundenname"),
    "erp_customer_no": ("erp_customer_no", "kundennummer", "kundennr",
                        "kdnr", "erp", "customer_no", "nummer"),
    "domains": ("domains", "domain", "domänen", "domaenen",
                "maildomains", "email_domains"),
    "contacts": ("contacts", "contact_emails", "kontakte", "emails",
                 "e-mails", "ansprechpartner", "contact emails"),
}


@dataclass
class ImportReport:
    customers_created: int = 0
    customers_updated: int = 0
    domains_added: int = 0
    contacts_added: int = 0
    contacts_updated: int = 0
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (f"Kunden neu {self.customers_created}, aktualisiert "
                f"{self.customers_updated} · Domains neu "
                f"{self.domains_added} · Kontakte neu "
                f"{self.contacts_added}, aktualisiert "
                f"{self.contacts_updated} · Warnungen "
                f"{len(self.warnings)}")


def read_rows(payload: bytes) -> list[dict]:
    """CSV bytes -> [{name, erp_customer_no, domains, contacts}]."""
    from app.parsing import _sniff_delimiter, decode_text

    lines = decode_text(payload).splitlines()
    delimiter = _sniff_delimiter(lines) or ";"
    reader = csv.reader(lines, delimiter=delimiter)
    header = next(reader, None)
    if not header:
        return []
    columns = {}
    for index, raw in enumerate(header):
        key = raw.strip().lower()
        for canonical, aliases in _HEADER_ALIASES.items():
            if key in aliases and canonical not in columns:
                columns[canonical] = index
    if "erp_customer_no" not in columns:
        raise SystemExit("Spalte erp_customer_no (Kundennummer) fehlt — "
                         f"gefunden: {header}")
    rows = []
    for line, record in enumerate(reader, start=2):
        if not any(cell.strip() for cell in record):
            continue
        row = {key: (record[i].strip() if i < len(record) else "")
               for key, i in columns.items()}
        row["_line"] = line
        # cells beyond the header: typically a second contact separated
        # by the file's own delimiter — reported, never dropped silently
        row["_extra"] = [cell.strip() for cell in record[len(header):]
                         if cell.strip()]
        rows.append(row)
    return rows


def _split_domains(value: str) -> list[str]:
    return [d.strip().lower().lstrip("@").rstrip(".")
            for d in re.split(r"[;,\s]+", value or "") if d.strip()]


def _split_contacts(value: str) -> list[tuple[str, str]]:
    """(email, name) pairs from 'a@b.at; Name <c@d.at>'."""
    out = []
    for item in re.split(r"[;,\n]+", value or ""):
        item = item.strip()
        if not item:
            continue
        name, address = email.utils.parseaddr(item)
        out.append((address.strip().lower(), name.strip()))
    return out


def import_customers(session, rows: list[dict]) -> ImportReport:
    """The upsert. Caller owns commit/rollback."""
    from app.intake import is_freemail, is_internal

    report = ImportReport()
    seen: dict[str, int] = {}
    for index, row in enumerate(rows, start=2):
        line = row.get("_line", index)
        if row.get("_extra"):
            report.warnings.append(
                f"Zeile {line}: überzählige Spalte(n) ignoriert "
                f"({'; '.join(row['_extra'])}) — mehrere Kontakte/Domains "
                f"mit Komma trennen oder die Zelle in Anführungszeichen")
        number = (row.get("erp_customer_no") or "").strip()
        name = (row.get("name") or "").strip()
        if not number:
            report.warnings.append(f"Zeile {line}: keine Kundennummer — "
                                   f"übersprungen")
            continue
        if number in seen:
            report.warnings.append(
                f"Zeile {line}: Kundennummer {number} doppelt (schon "
                f"Zeile {seen[number]}) — Angaben zusammengeführt")
        seen[number] = line

        customer = session.execute(
            select(Customer).where(Customer.erp_customer_no == number)
        ).scalars().first()
        if customer is None:
            if not name:
                report.warnings.append(f"Zeile {line}: Kunde {number} ohne "
                                       f"Namen — übersprungen")
                continue
            customer = Customer(name=name[:255], erp_customer_no=number)
            session.add(customer)
            session.flush()
            report.customers_created += 1
        elif name and customer.name != name[:255]:
            customer.name = name[:255]
            report.customers_updated += 1

        for domain in _split_domains(row.get("domains", "")):
            if not _DOMAIN_RE.match(domain):
                report.warnings.append(f"Zeile {line}: Domain {domain!r} "
                                       f"ungültig — übersprungen")
                continue
            if is_freemail(domain):
                report.warnings.append(
                    f"Zeile {line}: {domain} ist ein Freemail-Anbieter, "
                    f"keine Firmendomain — nicht übernommen (Adressen "
                    f"als Kontakte eintragen)")
                continue
            if is_internal("x@" + domain):
                report.warnings.append(f"Zeile {line}: {domain} ist eine "
                                       f"eigene Domain — nicht übernommen")
                continue
            owner = session.execute(
                select(CustomerDomain).where(CustomerDomain.domain == domain)
            ).scalars().first()
            if owner is not None:
                if owner.customer_id != customer.id:
                    report.warnings.append(
                        f"Zeile {line}: Domain {domain} gehört bereits "
                        f"einem anderen Kunden — Konflikt, nicht "
                        f"verschoben")
                continue
            legacy = session.execute(
                select(Customer.id).where(
                    func.lower(Customer.default_email_domain) == domain,
                    Customer.id != customer.id)).scalars().first()
            if legacy is not None:
                report.warnings.append(
                    f"Zeile {line}: Domain {domain} ist bei einem anderen "
                    f"Kunden als Standard-Domain hinterlegt — Anfragen "
                    f"dieser Domain werden als mehrdeutig markiert")
            session.add(CustomerDomain(customer_id=customer.id,
                                       domain=domain))
            session.flush()
            report.domains_added += 1

        for address, contact_name in _split_contacts(
                row.get("contacts", "")):
            if not _EMAIL_RE.match(address):
                report.warnings.append(f"Zeile {line}: Kontakt "
                                       f"{address!r} ungültig — übersprungen")
                continue
            if is_internal(address):
                report.warnings.append(f"Zeile {line}: {address} ist eine "
                                       f"eigene Adresse — nicht übernommen")
                continue
            contact = session.execute(
                select(CustomerContact)
                .where(CustomerContact.email == address)).scalars().first()
            if contact is None:
                session.add(CustomerContact(
                    customer_id=customer.id, email=address,
                    name=contact_name[:255] or None))
                session.flush()
                report.contacts_added += 1
            elif contact.customer_id != customer.id:
                report.warnings.append(
                    f"Zeile {line}: Kontakt {address} gehört bereits einem "
                    f"anderen Kunden — Konflikt, nicht verschoben")
            elif contact_name and contact.name != contact_name[:255]:
                contact.name = contact_name[:255]
                report.contacts_updated += 1
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Kundenstamm (CSV) importieren — idempotent")
    parser.add_argument("csv_file")
    parser.add_argument("--dry-run", action="store_true",
                        help="nur prüfen und berichten, nichts speichern")
    args = parser.parse_args(argv)

    from app.db import SessionLocal

    rows = read_rows(pathlib.Path(args.csv_file).read_bytes())
    session = SessionLocal()
    try:
        report = import_customers(session, rows)
        if args.dry_run:
            session.rollback()
        else:
            session.commit()
    finally:
        session.close()
    for warning in report.warnings:
        print(f"WARNUNG {warning}")
    print(("TROCKENLAUF — nichts gespeichert. " if args.dry_run else "")
          + report.summary())
    return 0


if __name__ == "__main__":
    sys.exit(main())

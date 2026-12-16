"""Tender-desk part of the demo (python -m scripts.demo tender).

  1. DEMO SCOPE: each story procedure (demo/tender/story.json, real
     published TED notices) gets a demo_scope event. The fictional
     company (config/company_profile.demo.json) and the DEMO evidence
     count for those procedures ONLY (app/tenders/profile.profile_for,
     evidence._match_all) and their verdicts carry the DEMO mark. The
     box's config/company_profile.json is never written — the demo used
     to copy its profile there, and every REAL procedure on a box that
     also runs the radar was then judged on demo facts. A copy left by
     that old behaviour (same facts) is removed.
  2. DEMO evidence library: fictional certificates, insurance, register
     extract, reference and manufacturer certificate, each a small PDF
     stamped 'DEMO – fiktiv' under evidence/demo/ and an evidence_item
     row with attributes demo=true (idempotent by demo_key). The
     Nachweis-Check and the package assembly mark every such row
     'DEMO-Nachweis — nicht einreichen' (app/tenders/evidence_status.py)
  3. the story procedures: a notice the radar has not polled (a fresh
     demo box never has — the radar is dormant until TENDER_SOURCES is
     set, and its window covers only the last days) is ingested from
     its committed eForms XML in demo/tender/eforms/ (the publication as
     TED serves it; re-use is free, Decision 2011/833/EU) through the
     eForms parser and store.ingest; the XML is also archived as the
     notice's eForms document when it has none. Then the real stages:
     criteria harvest, evidence match (the `tender_assess --evidence`
     step), deterministic re-assessment. A story notice that can be
     neither found nor ingested is a FAILURE (exit code 1, so the start
     script warns) — the scene would otherwise be empty while every step
     reported success.

Nothing here calls an LLM; every write goes through the tender modules'
own functions (INSERT-only, generational runs)."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from app.db import SessionLocal

DEMO_DIR = Path(__file__).resolve().parent.parent / "demo"
EVIDENCE_DIR = Path("evidence") / "demo"
STAMP = "DEMO – fiktiv"


def demo_evidence(now: datetime) -> list[dict]:
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return [
        {"key": "iso9001", "kind": "zertifikat",
         "title": "ISO 9001:2015 Qualitätsmanagementsystem — DEMO (fiktiv)",
         "issuer": "DEMO-Zertifizierungsstelle (fiktiv)",
         "valid_from": today - timedelta(days=400),
         "valid_until": today + timedelta(days=700),
         "issued_at": today - timedelta(days=400),
         "attributes": {"norm": "ISO 9001:2015"}},
        {"key": "haftpflicht", "kind": "versicherung",
         "title": "Betriebshaftpflichtversicherung — DEMO (fiktiv)",
         "issuer": "DEMO-Versicherung AG (fiktiv)",
         "valid_from": today - timedelta(days=120),
         "valid_until": today + timedelta(days=245),
         "issued_at": today - timedelta(days=120),
         "attributes": {"deckung_eur": 5000000, "je": "schadensfall"}},
        {"key": "register", "kind": "registrierung",
         "title": "Firmenbuch- und Gewerberegisterauszug — DEMO (fiktiv)",
         "issuer": "DEMO-Registergericht (fiktiv)",
         "valid_from": None, "valid_until": None,
         "issued_at": today - timedelta(days=12),
         "attributes": {"register": "Firmenbuch, Gewerberegister"}},
        {"key": "referenz_wasser", "kind": "referenz",
         "title": "Referenz Wasserverband Sonnleiten 2025: Absperrklappen "
                  "DN100–DN300 — DEMO (fiktiv)",
         "issuer": "Wasserverband Sonnleiten (fiktiv)",
         "valid_from": None, "valid_until": None,
         "issued_at": today - timedelta(days=200),
         "contact": "fiktive Ansprechperson (DEMO)",
         "attributes": {"families": ["absperrklappe"], "dn_min": 100,
                        "dn_max": 300, "pn": [16], "domain": "wasser",
                        "year": 2025, "value_eur": 85000}},
        {"key": "dvgw_hersteller", "kind": "hersteller-zertifikat",
         "title": "DVGW-Zertifikat Absperrklappen (Hersteller) — "
                  "DEMO (fiktiv)",
         "issuer": "DEMO-Armaturenwerk (fiktiv)",
         "valid_from": today - timedelta(days=300),
         "valid_until": today + timedelta(days=800),
         "issued_at": today - timedelta(days=300),
         "attributes": {"manufacturer": "demo-armaturenwerk",
                        "cert": "DVGW", "families": ["absperrklappe"]}},
    ]


def ensure_profile() -> str:
    """Never writes the box's profile. Removes a copy of the demo
    profile an older demo wrote there (it judged every real
    procedure on fictional facts); anything else stays untouched."""
    from app.tenders.profile import PROFILE_PATH, is_demo_profile_copy
    if PROFILE_PATH.exists() and is_demo_profile_copy(PROFILE_PATH):
        PROFILE_PATH.unlink()
        return (f"alte Kopie des DEMO-Firmenprofils aus {PROFILE_PATH} "
                f"entfernt — die Demo-Verfahren nutzen das DEMO-Profil, "
                f"alle anderen das echte (oder keines)")
    return ("Firmenprofil unverändert — das DEMO-Profil gilt nur für die "
            "Demo-Verfahren")


def mark_demo_scope(session, procedure) -> bool:
    """The demo_scope event (append-only): from now on this procedure is
    judged on the demo company and may use DEMO evidence. -> newly
    marked?"""
    from app.tenders.assess import ACTOR
    from app.tenders.procedure import record_event
    from app.tenders.profile import DEMO_SCOPE_EVENT, is_demo_procedure
    if is_demo_procedure(session, procedure):
        return False
    record_event(session, procedure, ACTOR, DEMO_SCOPE_EVENT, {
        "reason": "Demo-Verfahren (scripts.demo tender): fiktives "
                  "Firmenprofil und DEMO-Nachweise"})
    session.flush()
    return True


def render_pdf(entry: dict, path: Path) -> None:
    """A one-page fictional document, stamped diagonally."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    path.parent.mkdir(parents=True, exist_ok=True)
    pdf = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    width, height = A4
    pdf.setTitle(entry["title"])
    pdf.setFont("Helvetica-Bold", 15)
    pdf.drawString(60, height - 90, entry["title"][:70])
    pdf.setFont("Helvetica", 11)
    lines = [f"Aussteller: {entry['issuer']}",
             "Inhaber: Alpenarmatur Handels GmbH (DEMO)"]
    for label, key in (("gültig ab", "valid_from"),
                       ("gültig bis", "valid_until"),
                       ("ausgestellt", "issued_at")):
        if entry.get(key):
            lines.append(f"{label}: {entry[key]:%d.%m.%Y}")
    for key, value in sorted(entry["attributes"].items()):
        lines.append(f"{key}: {value}")
    y = height - 130
    for line in lines:
        pdf.drawString(60, y, line[:95])
        y -= 18
    pdf.saveState()
    pdf.setFillColorRGB(0.85, 0.1, 0.1, alpha=0.25)
    pdf.setFont("Helvetica-Bold", 80)
    pdf.translate(width / 2, height / 2)
    pdf.rotate(35)
    pdf.drawCentredString(0, 0, STAMP)
    pdf.restoreState()
    pdf.setFont("Helvetica-Bold", 10)
    pdf.setFillColorRGB(0.7, 0, 0)
    pdf.drawString(60, 60, "Fiktiver Nachweis für Vorführzwecke — "
                           "DEMO-Nachweis — nicht einreichen")
    pdf.showPage()
    pdf.save()


def ensure_evidence(session, now: datetime) -> tuple[int, int]:
    """Create missing DEMO rows (never a second row per demo_key) and
    (re)write their files. -> (created, present)."""
    from app.models import EvidenceItem
    created = present = 0
    for entry in demo_evidence(now):
        path = EVIDENCE_DIR / f"{entry['key']}.pdf"
        existing = session.execute(select(EvidenceItem).where(
            EvidenceItem.attributes["demo_key"].astext == entry["key"])
        ).scalars().first()
        if existing is None:
            session.add(EvidenceItem(
                kind=entry["kind"], title=entry["title"],
                issuer=entry["issuer"],
                attributes={**entry["attributes"], "demo": True,
                            "demo_key": entry["key"]},
                valid_from=entry["valid_from"],
                valid_until=entry["valid_until"],
                issued_at=entry["issued_at"],
                file_path=path.as_posix(),
                contact_person=entry.get("contact"),
                notes="DEMO – fiktiver Eintrag für Vorführzwecke"))
            created += 1
        else:
            present += 1
        if not path.exists():
            render_pdf(entry, path)
    session.flush()
    return created, present


def _eforms_copy(source_notice_id: str) -> Path:
    return DEMO_DIR / "tender" / "eforms" / f"{source_notice_id}.xml"


def ensure_notice(session, entry: dict):
    """-> (notice or None, how). The story notice as the radar stored
    it, else ingested from the committed eForms XML: parse_notice reads
    the publication, store.ingest scores and stores it (idempotent on
    source + id, a later radar poll of the same notice is a no-op). The
    row keeps the story's source and TED id; raw_ref stays empty — a TED
    row archives the search-API hit, which the demo does not have, and
    the XML itself becomes the notice's eForms document (ensure_eforms)."""
    from app.models import TenderNotice
    from app.tenders import at_eforms, safexml
    from app.tenders.store import ingest
    notice = session.execute(select(TenderNotice).where(
        TenderNotice.source == entry["source"],
        TenderNotice.source_notice_id == entry["source_notice_id"])
    ).scalars().first()
    if notice is not None:
        return notice, "vorhanden"
    copy = _eforms_copy(entry["source_notice_id"])
    if not copy.exists():
        return None, (f"nicht in dieser Datenbank und keine eForms-XML "
                      f"unter {copy.as_posix()}")
    payload = copy.read_bytes()
    record = at_eforms.parse_notice(
        payload, entry["source_notice_id"],
        f"https://ted.europa.eu/de/notice/-/detail/"
        f"{entry['source_notice_id']}")
    if record is None:
        return None, f"eForms-XML {copy.name} nicht lesbar"
    record.update(
        source=entry["source"],
        buyer_country=at_eforms.buyer_country(safexml.fromstring(payload)),
        raw_payload=None)
    notice, _ = ingest(session, record)
    session.flush()
    return notice, "aus demo/tender/eforms angelegt"


def ensure_eforms(notice) -> str:
    """The notice's eForms XML: archived already, or the committed copy
    of the published notice archived through the documents module."""
    from app import rawstore
    from app.tenders.documents import _archive_eforms
    if notice.eforms_ref:
        resolved = rawstore.resolve(notice.eforms_ref)
        return ("vorhanden" if resolved is not None and resolved.exists()
                else "archiviert, Datei fehlt")
    copy = _eforms_copy(notice.source_notice_id)
    if not copy.exists():
        return "keine eForms-XML"
    _archive_eforms(notice, copy.read_bytes())
    return "aus demo/tender/eforms archiviert"


def prepare_procedure(session, notice, profile: dict) -> dict:
    from app.models import CriterionEvidence, TenderCriterion
    from app.tenders.assess import ACTOR, harvest_notice_criteria, refresh_procedure
    from app.tenders.evidence import match_procedure, refresh_coverage
    from app.tenders.gonogo import assess_procedure
    from app.tenders.procedure import procedure_for_notice, record_event

    eforms = ensure_eforms(notice)
    # the scope first: every verdict below is computed as a demo verdict
    procedure = procedure_for_notice(session, notice, ACTOR)
    session.flush()
    mark_demo_scope(session, procedure)
    substantive = session.execute(select(TenderCriterion.id).where(
        TenderCriterion.notice_id == notice.id,
        TenderCriterion.code.is_distinct_from("none-found")).limit(1)
    ).first()
    harvested = False
    if substantive is None:
        harvest_notice_criteria(session, notice, profile)
        harvested = True
    procedure = procedure_for_notice(session, notice, ACTOR)
    session.flush()
    stored = session.execute(select(CriterionEvidence.id).where(
        CriterionEvidence.procedure_id == procedure.id).limit(1)).first()
    if stored is None:
        # the operator's `tender_assess --evidence` step, one procedure
        coverage = match_procedure(session, procedure, profile)
        verdict = assess_procedure(session, procedure, profile, coverage)
        procedure.verdict = verdict.verdict
        procedure.verdict_reasons = verdict.reasons
        procedure.assessed_at = datetime.now(timezone.utc)
        record_event(session, procedure, ACTOR, "evidence_run", {
            "gedeckt": coverage.gedeckt, "beschaffbar": coverage.beschaffbar,
            "fehlt": coverage.fehlt, "unklar": coverage.unklar,
            "verdict": verdict.verdict})
    else:
        refresh_coverage(session, procedure, profile)
    refresh_procedure(session, procedure, profile)
    return {"procedure": procedure, "eforms": eforms,
            "harvested": harvested}


def run(story: list[dict]) -> int:
    from app.tenders.missing import missing_proof
    from app.tenders.profile import demo_profile

    print(ensure_profile())
    profile = demo_profile()
    now = datetime.now(timezone.utc)
    session = SessionLocal()
    failures = 0
    try:
        created, present = ensure_evidence(session, now)
        session.commit()
        print(f"DEMO-Nachweise: {created} neu, {present} vorhanden "
              f"(Dateien unter {EVIDENCE_DIR.as_posix()}/)")
        for entry in story:
            try:
                with session.begin_nested():
                    notice, how = ensure_notice(session, entry)
                    if notice is None:
                        raise LookupError(how)
                    done = prepare_procedure(session, notice, profile)
                session.commit()
            except Exception as exc:          # noqa: BLE001 — reported
                session.rollback()
                failures += 1
                print(f"FEHLER {entry['source_notice_id']}: "
                      f"{type(exc).__name__}: {exc}")
                continue
            procedure = done["procedure"]
            report = missing_proof(session, procedure) or {}
            counts = report.get("counts") or {}
            print(f"{procedure.title[:70]}\n"
                  f"  Rolle: {entry['rolle']}\n"
                  f"  Bekanntmachung: {how} · "
                  f"eForms: {done['eforms']} · Verdikt: "
                  f"{procedure.verdict} ({procedure.status}) · "
                  f"Nachweis-Check: " + ", ".join(
                      f"{n} {s}" for s, n in counts.items()) + " · "
                  f"DEMO-Nachweise: {report.get('demo_evidence', 0)}\n"
                  f"  /tenders/{procedure.id}")
    finally:
        session.close()
    return 1 if failures else 0


if __name__ == "__main__":
    print(json.dumps([e["key"] for e in demo_evidence(
        datetime.now(timezone.utc))]))

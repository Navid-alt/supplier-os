"""Bid-package assembly (T6b, ratified 2026-08-09) — deterministic
bookkeeping from the Nachweis-Check to a submission-ready directory:

    evidence/packages/<procedure-id>/
        00_MANIFEST.json          what's in here, what's missing, why
        01_Checkliste.pdf         the human's pre-upload walkthrough
        10_Nachweise/             copies of every gedeckt evidence file
        20_Erklaerungen/          template-filled Eigenerklärungen
        30_Preisblatt/            X84 + Preisblatt.xlsx (T6a)
        40_Begleitschreiben.md    the tender_draft output (T6d), once
                                  approved — absent until then
        50_Antworten/             DRAFT answers to buyer questions (E3,
                                  app/tenders/answers.py) — survive
                                  re-assembly, listed in the manifest

Assembly NEVER invents: a gedeckt row without a file on disk becomes a
manifest gap, a beschaffbar declaration without a matching template
becomes a manifest to-do, and the package is complete only when the
manifest says zero gaps. Declaration templates are FIXED text
(config/erklaerungen/*.md, legal-review-pending wording) with
placeholder substitution — the follow-up-touches precedent: legal
statements are templates, never LLM output. The system never submits;
this directory is what the human carries onto the platform."""

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from app.models import (
    CriterionEvidence,
    EvidenceItem,
    TenderCriterion,
    TenderDocument,
    TenderPosition,
    TenderProcedure,
)
from app.tenders.answers import manifest_entries
from app.tenders.evidence_status import DEMO_FILE_PREFIX, DEMO_MARK, is_demo_evidence
from app.tenders.missing import _frist_label
from app.tenders.profile import load_profile
from app.time_utils import VIENNA

TEMPLATE_DIR = Path("config/erklaerungen")
PACKAGE_ROOT = Path("evidence/packages")

_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def _fill_template(text: str, context: dict) -> tuple[str, list[str]]:
    """Placeholder substitution; UNFILLED placeholders are returned as
    gaps, never silently left as braces in a legal document."""
    missing: list[str] = []

    def _sub(match):
        key = match.group(1)
        value = context.get(key)
        if value in (None, ""):
            missing.append(key)
            return f"[{key} FEHLT]"
        return str(value)

    return _PLACEHOLDER_RE.sub(_sub, text), sorted(set(missing))


# template stem -> demand tokens (folded substring test); token lists
# mirror the matcher's declaration designators — one vocabulary, two
# consumers. Tokens are SPECIFIC phrases: a bare '123' pinned the GWB
# declaration onto any criterion containing that number (review find —
# a wrongly auto-filed legal declaration masks the real Nachweis)
TEMPLATE_TOKENS = {
    "123-124-gwb": ("§§ 123", "§ 123", "123 und 124", "123, 124",
                    "ausschlussgründe", "ausschlussgruende",
                    "eigenerklärung zur zuverlässigkeit",
                    "eigenerklaerung zur zuverlaessigkeit"),
    "russland-833-2014": ("833/2014", "russland", "russisch",
                          "sanktionspaket"),
    "milog": ("milog", "mindestlohn", "19 abs. 3"),
}

# what the cover letter calls each template: the letter to the buyer
# must name DOCUMENTS, never our folder layout or file ids
TEMPLATE_LABELS = {
    "123-124-gwb": "Eigenerklärung §§ 123, 124 GWB",
    "milog": "Erklärung § 19 Abs. 3 MiLoG",
    "russland-833-2014": "Erklärung Art. 5k VO (EU) 833/2014",
}

# templates that cite ONE national law. The demand tokens are generic
# ("Ausschlussgründe"), so an Austrian criterion drew the GWB
# declaration — a legal document citing the wrong country's statute
# (AT: § 78 BVergG 2018, verified on RIS 2026-09-25). Outside its
# jurisdiction, or with the buyer country unknown, the template is a
# to-do, never auto-filled. Art. 5k VO 833/2014 is EU law: no entry.
TEMPLATE_JURISDICTION = {
    "123-124-gwb": ("DE", "Ausschlussgründe in AT: § 78 BVergG 2018"),
    "milog": ("DE", "MiLoG ist deutsches Recht"),
}


def _template_for(designators: str) -> Path | None:
    """Deterministic template lookup via demand tokens; first match in
    sorted stem order wins."""
    if not TEMPLATE_DIR.exists():
        return None
    folded = designators.lower()
    for stem in sorted(TEMPLATE_TOKENS):
        if any(token in folded for token in TEMPLATE_TOKENS[stem]):
            path = TEMPLATE_DIR / f"{stem}.md"
            if path.exists():
                return path
    return None


BIDDER_REQUIRED = (("company_name", "Name1"), ("street", "Street"),
                   ("pcode", "PCode"), ("city", "City"))

DEMO_PROFILE_GAP = ("DEMO-Firmenprofil — nicht einreichen: Bieteradresse, "
                    "X84-Bieterblock und Erklärungen nennen die fiktive "
                    "Demo-Firma (Demo-Verfahren aus scripts.demo tender)")


def _vienna_iso(moment: datetime | None) -> str | None:
    # Vienna like "assembled" and like the Zeitplan the same package
    # prints: rendered from UTC, a deadline just after local midnight
    # showed the PREVIOUS day in the manifest and checklist
    return moment.astimezone(VIENNA).isoformat() if moment else None


def _latest_match(session, procedure):
    return session.execute(select(
        CriterionEvidence.match_run, CriterionEvidence.created_at).where(
        CriterionEvidence.procedure_id == procedure.id,
    ).order_by(CriterionEvidence.created_at.desc(),
               CriterionEvidence.match_run).limit(1)).first()


def package_basis(session, procedure: TenderProcedure) -> dict:
    """What an assembly rests on: the Nachweis-Abgleich run it copied
    from and the deadlines its Zeitplan and Stichtag came from. Stored
    in the manifest; the ready gate recomputes it and refuses a manifest
    whose basis moved (package_staleness)."""
    latest = _latest_match(session, procedure)
    return {"match_run": str(latest[0]) if latest else None,
            "deadline": _vienna_iso(procedure.deadline),
            "deadline_latest": _vienna_iso(procedure.deadline_latest),
            "deadline_kind": procedure.deadline_kind}


_BASIS_LABELS = (("deadline", "Frist"),
                 ("deadline_latest", "letzte Losfrist"),
                 ("deadline_kind", "Fristart"))


def package_staleness(session, procedure: TenderProcedure,
                      manifest: dict) -> list[str]:
    """Why an assembled manifest no longer describes the package the
    human would sign off; [] = current. The daily re-assessment writes a
    new Nachweis-Abgleich run when a deadline moves or a certificate
    expires — and withdraws a sign-off — but the folder on disk stays as
    assembled: without this check 'Paket freigeben' re-granted the
    withdrawn sign-off at once over the stale folder (the expiring
    certificate still in 10_Nachweise, the renewal nowhere named). A
    manifest from before this check (no basis keys) counts as stale."""
    from app.tenders.evidence import coverage_from_rows
    current = package_basis(session, procedure)
    reasons: list[str] = []
    if manifest.get("match_run") != current["match_run"]:
        reasons.append(
            "Nachweis-Abgleich hat sich seit der Zusammenstellung "
            "geändert (neuer Abgleichslauf) — Paket neu zusammenstellen "
            "(tender_package)")
    for key, label in _BASIS_LABELS:
        if key not in manifest or manifest[key] != current[key]:
            reasons.append(
                f"{label} seit der Zusammenstellung geändert "
                f"({manifest.get(key) or '—'} → {current[key] or '—'}) "
                f"— Paket neu zusammenstellen (tender_package)")
    if current["match_run"] is not None \
            and coverage_from_rows(session, procedure) is None:
        # criteria arrived after the latest run (document/LLM split):
        # their Nachweise are in neither the run nor the folder
        reasons.append(
            "neue Kriterien seit dem letzten Nachweis-Abgleich — erst "
            "tender_assess --evidence, dann Paket neu zusammenstellen")
    return reasons


def ready_refusal(session, procedure: TenderProcedure):
    """The package_ready gate (the API's 'ready' decision): None = the
    sign-off may be given; else the 409 detail. The caller holds the
    procedure's row lock, so a concurrent re-assessment either lands
    before this reads the latest run or withdraws afterwards."""
    manifest_path = PACKAGE_ROOT / str(procedure.id) / "00_MANIFEST.json"
    if not manifest_path.exists():
        return "kein Paket zusammengestellt — erst tender_package ausführen"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "Paket-Manifest unlesbar — Paket neu zusammenstellen"
    if manifest.get("gaps"):
        return {"error": "Paket hat offene Lücken — Freigabe verweigert",
                "gaps": manifest["gaps"][:20]}
    stale = package_staleness(session, procedure, manifest)
    if stale:
        return {"error": "Paket veraltet — neu zusammenstellen, Freigabe "
                         "verweigert",
                "gaps": stale}
    return None


def _reset_package_dirs(package_dir: Path) -> None:
    """Remove the previous manifest first so a crashed assembly never leaves a
    stale zero-gap manifest behind, then rebuild the three output folders."""
    (package_dir / "00_MANIFEST.json").unlink(missing_ok=True)
    for sub in ("10_Nachweise", "20_Erklaerungen", "30_Preisblatt"):
        target = package_dir / sub
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)


def _add_anlage(manifest: dict, label: str) -> None:
    if label and label not in manifest["anlagen"]:
        manifest["anlagen"].append(label)


def _collect_covered_evidence(
    session, match: CriterionEvidence, quote: str,
    package_dir: Path, manifest: dict,
) -> None:
    item = (session.get(EvidenceItem, match.evidence_id)
            if match.evidence_id else None)
    if item is None or not item.file_path:
        manifest["gaps"].append(
            f"gedeckt ohne Datei: {item.title if item else '?'}"
            f" — Datei in der Bibliothek nachtragen ({quote})")
        return
    # Evidence files live under the repo/box evidence/ dir (relative to the
    # working dir), not under the raw store.
    source = Path(item.file_path)
    if not source.exists():
        manifest["gaps"].append(
            f"Datei fehlt auf der Platte: {item.file_path} ({item.title})")
        return
    # ID-prefixed target so two Nachweise sharing a basename never overwrite.
    name = f"{item.id.hex[:8]}_{source.name}"
    if is_demo_evidence(item):
        target = package_dir / "10_Nachweise" / f"{DEMO_FILE_PREFIX}{name}"
        shutil.copy2(source, target)
        manifest["files"].append(str(target.relative_to(package_dir)))
        manifest.setdefault("demo_evidence", []).append(item.title)
        manifest["gaps"].append(
            f"{DEMO_MARK}: {item.title} — fiktiver Demo-Eintrag, "
            f"vor der Abgabe durch den echten Nachweis ersetzen ({quote})")
        return
    target = package_dir / "10_Nachweise" / name
    shutil.copy2(source, target)
    manifest["files"].append(str(target.relative_to(package_dir)))
    _add_anlage(manifest, item.title)


def _collect_obtainable_template(
    procedure: TenderProcedure, match: CriterionEvidence, quote: str,
    context: dict, package_dir: Path, manifest: dict,
) -> None:
    template = _template_for(match.reasons + " " + quote)
    if template is None:
        # 160 chars preserves the evidence name, expiry, and deadline.
        manifest["todos"].append(
            f"beschaffbar, keine Vorlage: {quote} — ({match.reasons[:160]})")
        return
    jurisdiction = TEMPLATE_JURISDICTION.get(template.stem)
    if jurisdiction and procedure.buyer_country != jurisdiction[0]:
        manifest["todos"].append(
            f"beschaffbar: {quote} — Vorlage {template.name} "
            f"zitiert {jurisdiction[0]}-Recht, Verfahren ist "
            f"{procedure.buyer_country or 'Land unbekannt'} "
            f"({jurisdiction[1]}) — passende Erklärung manuell erstellen")
        return
    filled, missing = _fill_template(
        template.read_text(encoding="utf-8"), context)
    target = package_dir / "20_Erklaerungen" / f"{template.stem}.md"
    target.write_text(filled, encoding="utf-8", newline="\n")
    manifest["files"].append(str(target.relative_to(package_dir)))
    _add_anlage(manifest, TEMPLATE_LABELS.get(template.stem, template.stem))
    for key in missing:
        manifest["gaps"].append(
            f"Platzhalter unausgefüllt in {template.name}: "
            f"{key} (Profil ergänzen)")


def _collect_price_sheets(
    session, procedure: TenderProcedure, x84s: dict,
    price_table: Path | None, package_dir: Path, manifest: dict,
) -> None:
    for document_id, payload in sorted(x84s.items()):
        # One file per LV document so multi-lot passes never overwrite each other.
        name = (f"Angebot_{document_id[:8]}.x84" if document_id
                else "Angebot.x84")
        target = package_dir / "30_Preisblatt" / name
        target.write_bytes(payload)
        manifest["files"].append(str(target.relative_to(package_dir)))
        _add_anlage(manifest, "Preisblatt")
    if price_table is not None and Path(price_table).exists():
        target = package_dir / "30_Preisblatt" / Path(price_table).name
        shutil.copy2(price_table, target)
        manifest["files"].append(str(target.relative_to(package_dir)))
        _add_anlage(manifest, "Preisblatt")
    unpriced = session.execute(select(TenderPosition).where(
        TenderPosition.notice_id.in_(select(TenderDocument.notice_id)
            .join(TenderCriterion,
                  TenderCriterion.notice_id == TenderDocument.notice_id)
            .where(TenderCriterion.procedure_id == procedure.id)),
    ).limit(1)).first()
    if not x84s and price_table is None and unpriced is not None:
        manifest["todos"].append("kein Preisblatt beigelegt — "
                                 "tender_package --priced-lv ausführen")


def assemble_package(session, procedure: TenderProcedure,
                     x84_payload: bytes | None = None,
                     price_table: Path | None = None,
                     extra_todos: list | None = None,
                     x84_payloads: dict | None = None) -> dict:
    """One assembly pass -> manifest dict (also written into the
    package). Idempotent: re-assembly rebuilds the directory from
    current state — stale files from a previous pass are REMOVED first
    (a lingering outdated declaration in a signed-off directory is
    worse than an empty one); the manifest's gap list is the completion
    gate the package_ready human edge enforces (API refuses 'ready'
    while gaps exist)."""
    from app.tenders.profile import profile_for
    profile = profile_for(session, procedure, load_profile())
    now = datetime.now(timezone.utc)
    package_dir = PACKAGE_ROOT / str(procedure.id)
    _reset_package_dirs(package_dir)

    x84s = dict(x84_payloads or {})
    if x84_payload is not None:
        x84s.setdefault("", x84_payload)

    latest = _latest_match(session, procedure)
    manifest: dict = {
        "procedure_id": str(procedure.id),
        "title": procedure.title,
        "buyer_name": procedure.buyer_name,
        **package_basis(session, procedure),
        "assembled": now.astimezone(VIENNA).isoformat(),
        "files": [], "gaps": [], "todos": list(extra_todos or []),
        "anlagen": [],
        "antworten": manifest_entries(package_dir),
    }

    for profile_key, element in BIDDER_REQUIRED:
        if not profile.get(profile_key):
            manifest["gaps"].append(
                f"Bieteradresse unvollständig: {element} fehlt — "
                f"Profilfeld '{profile_key}' ergänzen")
    if profile.get("demo"):
        manifest["demo_profile"] = True
        manifest["gaps"].append(DEMO_PROFILE_GAP)
    if latest is None:
        manifest["gaps"].append(
            "kein Nachweis-Abgleich vorhanden — erst tender_assess "
            "--evidence ausführen")
        manifest["zeitplan"] = submission_schedule(procedure, manifest,
                                                   profile, now)
        _write_manifest(package_dir, manifest)
        return manifest

    from app.tenders.evidence import coverage_from_rows
    if coverage_from_rows(session, procedure) is None:
        manifest["gaps"].append(
            "Nachweis-Abgleich älter als die aktuellen Kriterien — erst "
            "tender_assess --evidence ausführen, dann neu zusammenstellen")
    rows = session.execute(select(CriterionEvidence, TenderCriterion)
        .join(TenderCriterion,
              CriterionEvidence.criterion_id == TenderCriterion.id)
        .where(CriterionEvidence.match_run == latest[0])
        .order_by(TenderCriterion.created_at, TenderCriterion.id)).all()

    context = {
        "firma": profile.get("company_name"),
        "datum": now.astimezone(VIENNA).date().isoformat(),
        "verfahren": procedure.title,
        "auftraggeber": procedure.buyer_name,
    }

    for match, criterion in rows:
        quote = (criterion.verbatim_quote or criterion.description
                 or "")[:100]
        if match.status == "gedeckt":
            _collect_covered_evidence(
                session, match, quote, package_dir, manifest)
        elif match.status == "beschaffbar":
            _collect_obtainable_template(
                procedure, match, quote, context, package_dir, manifest)
        elif match.status == "fehlt":
            manifest["gaps"].append(f"fehlt: {quote} — "
                                    f"{match.reasons[:100]}")
        else:
            manifest["todos"].append(f"menschlich prüfen: {quote} — "
                                     f"{match.reasons[:100]}")

    _collect_price_sheets(
        session, procedure, x84s, price_table, package_dir, manifest)
    manifest["zeitplan"] = submission_schedule(procedure, manifest,
                                               profile, now)
    _write_manifest(package_dir, manifest)
    return manifest


def submission_schedule(procedure: TenderProcedure, manifest: dict,
                        profile: dict,
                        now: datetime | None = None) -> dict:
    """Working-backwards schedule (D4): deadline minus QES lead (when
    availability is not confirmed), minus the longest beschaffbar lead,
    minus one buffer day. Deterministic; unknown deadline = an honest
    'unbekannt' schedule, never an invented date. Multi-lot: once the
    earliest lot has closed the schedule works back from the last lot
    (deadlines.next_door) — 'abgelaufen' only when every lot has."""
    from datetime import timedelta

    from app.tenders.deadlines import last_door, next_door
    now = now or datetime.now(timezone.utc)
    if procedure.deadline is None:
        return {"status": "unbekannt",
                "hinweis": "keine Frist bekannt — manuell klären"}
    # which door the schedule works back from: a two-stage procedure's
    # published deadline is the Teilnahmeantrag, not the Angebot
    art = {"teilnahme": "Teilnahmeantrag",
           "angebot": "Angebot"}.get(getattr(procedure, "deadline_kind",
                                              None))
    door = next_door(procedure, now)
    if door is None:
        return {"status": "abgelaufen",
                "frist": last_door(procedure).astimezone(
                    VIENNA).isoformat(),
                "frist_art": art,
                "hinweis": "Frist bereits abgelaufen"}
    lot_note = None
    if door != procedure.deadline:
        lot_note = (f"Frist des frühesten Loses "
                    f"{procedure.deadline.astimezone(VIENNA).date().isoformat()}"
                    f" abgelaufen — gerechnet auf die letzte Losfrist; "
                    f"Fristen einzelner Lose dazwischen in den Unterlagen "
                    f"prüfen")
    lead_days = 1                                  # buffer
    parts = ["1 Tag Puffer"]
    if profile.get("qes_available") is not True:
        lead_days += 3
        parts.append("3 Tage QES-Beschaffung (Verfügbarkeit im Profil "
                     "nicht bestätigt)")
    todo_leads = [t for t in manifest.get("todos", [])
                  if "beschaffbar" in t]
    if todo_leads:
        lead_days += 2
        parts.append(f"2 Tage für {len(todo_leads)} beschaffbare "
                     f"Nachweise")
    start_by = door - timedelta(days=lead_days)
    remaining = (door - now).days
    schedule = {
        "status": "knapp" if start_by <= now else "ok",
        "frist": door.astimezone(VIENNA).isoformat(),
        "frist_art": art,
        "spaetester_start": start_by.astimezone(VIENNA).date()
        .isoformat(),
        "resttage": remaining,
        "rechnung": " + ".join(parts),
    }
    if lot_note:
        schedule["hinweis"] = lot_note
    return schedule


def _write_manifest(package_dir: Path, manifest: dict) -> None:
    (package_dir / "00_MANIFEST.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1),
        encoding="utf-8", newline="\n")


def checklist_pdf(manifest: dict, path: str) -> None:
    from html import escape

    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    styles = getSampleStyleSheet()
    small = styles["BodyText"]
    small.fontSize = 8
    story = [Paragraph(f"Angebots-Checkliste: "
                       f"{escape(manifest['title'] or '?')}",
                       styles["Title"]),
             Paragraph(f"Auftraggeber: "
                       f"{escape(manifest['buyer_name'] or '?')} · "
                       f"{_frist_label(manifest)}: "
                       f"{(manifest['deadline'] or 'unbekannt')[:10]}"
                       f" · Stand: {manifest['assembled'][:10]}",
                       styles["Italic"]),
             Spacer(1, 4 * mm)]
    answers = [f"{a['datei']}: {a['frage'][:160]}"
               + (f" — Prüfhinweise: {' · '.join(a['hinweise'])}"
                  if a.get("hinweise") else "")
               for a in manifest.get("antworten", [])]
    sections = (("Im Paket", manifest["files"], ""),
                ("Offene Lücken — VOR Abgabe schließen",
                 manifest["gaps"], "✗ "),
                ("Zu prüfen / zu erledigen", manifest["todos"], "? "),
                ("Antwort-Entwürfe auf Bieterfragen — ENTWURF, vor "
                 "Verwendung prüfen", answers, "✎ "))
    for heading, entries, prefix in sections:
        story.append(Paragraph(f"{heading} ({len(entries)})",
                               styles["Heading2"]))
        if not entries:
            story.append(Paragraph("—", small))
        # criterion quotes carry <, &, umlauts — reportlab parses
        # Paragraph text as markup, so escape (review find: crash)
        story.extend(
            Paragraph(f"{prefix}{escape(str(entry))}", small)
            for entry in entries
        )
        story.append(Spacer(1, 3 * mm))
    story.append(Paragraph(
        "Abgabe erfolgt MANUELL über die Vergabeplattform (QES nicht "
        "vergessen). Dieses Paket ist eine Zusammenstellung — die "
        "rechtliche Prüfung der Erklärungen liegt beim Unterzeichner.",
        styles["Italic"]))
    SimpleDocTemplate(path, pagesize=A4).build(story)

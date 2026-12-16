"""Missing-proof report (T5d) — the per-procedure Fehlende-Nachweise-
Liste: what is on file (gedeckt), producible (beschaffbar), missing
(fehlt), and a human call (unklar). Computed from the LATEST match run's
criterion_evidence rows at call time (KPI philosophy: reports read
rows, they never cache); the German PDF is the ops artifact for a bid
meeting, framework-report style."""

from datetime import datetime, timezone
from xml.sax.saxutils import escape

from sqlalchemy import select

from app.models import CriterionEvidence, EvidenceItem, TenderCriterion, TenderProcedure
from app.tenders.evidence_status import DEMO_MARK, is_demo_evidence
from app.tenders.rechtslage import rechtslage_for
from app.time_utils import VIENNA

_ORDER = ("fehlt", "unklar", "beschaffbar", "gedeckt")
_HEADINGS = {
    "fehlt": "✗ Fehlt — Handlung nötig",
    "unklar": "? Menschliche Prüfung",
    "beschaffbar": "⚙ Beschaffbar",
    "gedeckt": "✓ Vorhanden",
}


def missing_proof(session, procedure: TenderProcedure) -> dict | None:
    """None = no match run yet (the report never invents an empty
    'all clear')."""
    latest = session.execute(select(
        CriterionEvidence.match_run, CriterionEvidence.created_at).where(
        CriterionEvidence.procedure_id == procedure.id,
    ).order_by(CriterionEvidence.created_at.desc(),
               CriterionEvidence.match_run).limit(1)).first()
    if latest is None:
        return None
    latest_run, matched_at = latest
    rows = session.execute(select(CriterionEvidence, TenderCriterion)
        .join(TenderCriterion,
              CriterionEvidence.criterion_id == TenderCriterion.id)
        .where(CriterionEvidence.match_run == latest_run)
        .order_by(TenderCriterion.created_at, TenderCriterion.id)
    ).all()
    sections: dict = {status: [] for status in _ORDER}
    demo_evidence = 0
    for match, criterion in rows:
        item = (session.get(EvidenceItem, match.evidence_id)
                if match.evidence_id is not None else None)
        demo = is_demo_evidence(item)
        demo_evidence += demo
        sections[match.status].append({
            "family": criterion.family,
            "quote": (criterion.verbatim_quote
                      or criterion.description or "")[:200],
            # the stored reasons stay as written at match time; the mark
            # is added wherever the report is read (screen, PDF, CLI)
            "reasons": (f"{DEMO_MARK}: {match.reasons}" if demo
                        else match.reasons),
            "demo": demo,
        })
    return {
        "procedure_id": str(procedure.id),
        "title": procedure.title,
        "buyer_name": procedure.buyer_name,
        # Vienna like "stand"/"abgleich" below and like the awards
        # report: rendered from UTC, a deadline just after local
        # midnight showed the PREVIOUS day on the operator's checklist
        "deadline": (procedure.deadline.astimezone(VIENNA).isoformat()
                     if procedure.deadline else None),
        "deadline_kind": procedure.deadline_kind,
        # AT only: which BVergG version governs (VergRG-2026 branch,
        # app/tenders/rechtslage.py) — it decides WHEN Leistungs-
        # fähigkeit must be proven; None for every other country
        "rechtslage": rechtslage_for(session, procedure),
        "verdict": procedure.verdict,
        "verdict_reasons": procedure.verdict_reasons,
        "stand": datetime.now(timezone.utc).astimezone(
            VIENNA).isoformat(),
        "abgleich": matched_at.astimezone(VIENNA).isoformat(),
        "match_run": str(latest_run),
        "counts": {status: len(sections[status]) for status in _ORDER},
        "demo_evidence": demo_evidence,
        "sections": sections,
    }


def _frist_label(report: dict) -> str:
    """Which door closes: a two-stage procedure's only published
    deadline is the Teilnahmeantrag, not the Angebot."""
    return {"teilnahme": "Teilnahmeantragsfrist",
            "angebot": "Angebotsfrist"}.get(report.get("deadline_kind"),
                                            "Frist")


def report_lines(report: dict) -> list[str]:
    lines = [f"Nachweis-Check: {report['title'] or '?'}",
             f"Auftraggeber: {report['buyer_name'] or '?'} · "
             f"{_frist_label(report)}: {(report['deadline'] or 'unbekannt')[:10]} · "
             f"Abgleich vom: {report['abgleich'][:10]} · "
             f"Stand: {report['stand'][:10]}",
             f"Verdikt: {report['verdict'] or '—'}"]
    if report.get("rechtslage"):
        lines.append(f"Rechtslage: {report['rechtslage']['text']}")
    if report.get("demo_evidence"):
        lines.append(f"ACHTUNG: {report['demo_evidence']} Zeile(n) stützen "
                     f"sich auf fiktive DEMO-Nachweise — {DEMO_MARK}")
    lines.append("")
    for status in _ORDER:
        entries = report["sections"][status]
        if not entries:
            continue
        lines.append(f"— {_HEADINGS[status]} ({len(entries)}) —")
        for entry in entries:
            lines.append(f"  [{entry['family']}] {entry['quote'][:90]}")
            lines.append(f"      {entry['reasons']}")
        lines.append("")
    return lines


def report_pdf(report: dict, path: str) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    styles = getSampleStyleSheet()
    small = styles["BodyText"]
    small.fontSize = 8
    # escape: reportlab's Paragraph parses a mini-markup and silently
    # swallows anything that looks like an unknown tag. The criterion
    # quotes are VERBATIM third-party text — a demand reading
    # "Lieferung < 5 Tage" lost its tail from the very document the
    # operator uses to decide what to submit.
    story = [Paragraph(f"Nachweis-Check: {escape(report['title'] or '?')}",
                       styles["Title"]),
             Paragraph(
                 f"Auftraggeber: {escape(report['buyer_name'] or '?')} · "
                 f"{_frist_label(report)}: {(report['deadline'] or 'unbekannt')[:10]} · "
                 f"Verdikt: {escape(report['verdict'] or '—')} · "
                 f"Stand: {report['stand'][:10]}", styles["Italic"])]
    if report.get("rechtslage"):
        story.append(Paragraph(
            f"Rechtslage: {escape(report['rechtslage']['text'])}", small))
    if report.get("demo_evidence"):
        story.append(Paragraph(
            f"<b>ACHTUNG: {report['demo_evidence']} Zeile(n) stützen sich "
            f"auf fiktive DEMO-Nachweise — {escape(DEMO_MARK)}</b>",
            small))
    story.append(Spacer(1, 4 * mm))
    for status in _ORDER:
        entries = report["sections"][status]
        if not entries:
            continue
        story.append(Paragraph(f"{_HEADINGS[status]} ({len(entries)})",
                               styles["Heading2"]))
        for entry in entries:
            story.append(Paragraph(
                f"<b>[{escape(entry['family'] or '')}]</b> "
                f"{escape(entry['quote'][:160])}", small))
            story.append(Paragraph(
                f"→ {escape(entry['reasons'] or '')}", small))
        story.append(Spacer(1, 3 * mm))
    SimpleDocTemplate(path, pagesize=A4).build(story)

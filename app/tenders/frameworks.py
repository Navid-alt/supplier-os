"""Expiring-frameworks report (M12 step T2) — the sales artifact.

Two honestly-labeled sections, never blended (ratified expiry tiers):

  1. Vergaben mit Laufzeitende — awards whose contract end is KNOWN,
     either stated by the source ('explizit') or start+duration
     ('berechnet', labeled). Recently expired entries stay listed for a
     year: "expired in March" usually means "re-tendering right now".
  2. Watch-Liste — frameworks (or unknown-framework awards) older than
     three years with NO known end date: "Vergabe vor über 3 Jahren —
     Neuausschreibung wahrscheinlich". A heuristic, and it says so.

Deterministic, computed from stored award rows at call time; the PDF is
a plain German one-pager for a sales meeting.
"""

from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

from sqlalchemy import func, select

from app.models import TenderAward
from app.time_utils import VIENNA
from app.time_utils import vienna_day_iso as _day

WATCH_AGE = timedelta(days=3 * 365)

EXPIRED_GRACE = timedelta(days=365)
SECTION_CAP = 200


def _entry(award: TenderAward, today: datetime) -> dict:
    end = award.contract_end
    status = None
    if end is not None:
        status = "abgelaufen" if end < today else "läuft"
    return {
        "buyer": award.buyer_name,
        "title": award.title,
        "winner": award.winner_name,
        "value": float(award.value) if award.value is not None else None,
        "currency": award.currency,
        "award_date": _day(award.award_date),
        "contract_end": _day(end),
        "expiry_basis": award.expiry_basis,
        # the base end can move: shown next to it, never folded into it
        "renewal_note": award.renewal_note,
        "status": status,
        "framework": ("Ja" if award.framework
                      else "unbekannt" if award.framework is None else "–"),
        "source": award.source,
    }


def _fold(text: str | None) -> str:
    return (text or "").lower()


WATCH_SCAN_CAP = 2000   # bound on the Python-filtered candidate scan


def framework_report(session, today: datetime | None = None) -> dict:
    today = today or datetime.now(timezone.utc)
    with_end = session.execute(select(TenderAward).where(
        TenderAward.contract_end.is_not(None),
        TenderAward.contract_end >= today - EXPIRED_GRACE,
    ).order_by(TenderAward.contract_end).limit(SECTION_CAP + 1)
    ).scalars().all()
    watch_rows = session.execute(select(TenderAward).where(
        TenderAward.contract_end.is_(None),
        TenderAward.award_date.is_not(None),
        TenderAward.award_date <= today - WATCH_AGE,
        TenderAward.framework.is_not(False),
    ).order_by(TenderAward.award_date).limit(WATCH_SCAN_CAP)
    ).scalars().all()
    # unknown-framework awards (kerndaten has no framework vocabulary)
    # join the watch list only when their own title names a framework —
    # otherwise a big award backfill floods the heuristic with ordinary
    # single contracts
    watch = [a for a in watch_rows
             if a.framework
             or "rahmen" in _fold(a.title)][:SECTION_CAP + 1]
    # awards with NEITHER a contract end NOR an award date fit neither
    # section — count them so they do not vanish from the report
    # entirely (the sales artifact must say what it cannot say)
    undated = session.execute(select(func.count()).select_from(
        TenderAward).where(
        TenderAward.contract_end.is_(None),
        TenderAward.award_date.is_(None),
    )).scalar_one()
    report = {
        # 'Stand' is a calendar day in OUR market's timezone — the UTC
        # day is yesterday until 02:00 Vienna time
        "generated": today.astimezone(VIENNA).isoformat(),
        "laufzeitende": [_entry(a, today) for a in with_end[:SECTION_CAP]],
        "watch": [_entry(a, today) for a in watch[:SECTION_CAP]],
        "undatiert": undated,
    }
    if (len(with_end) > SECTION_CAP or len(watch) > SECTION_CAP
            or len(watch_rows) >= WATCH_SCAN_CAP):
        report["truncated"] = (f"Anzeige auf {SECTION_CAP} Einträge je "
                               f"Abschnitt begrenzt")
    return report


def report_lines(report: dict) -> list[str]:
    lines = ["Auslaufende Vergaben & Rahmenvereinbarungen",
             f"Stand: {report['generated'][:10]}", ""]
    lines.append("— Vergaben mit bekanntem Laufzeitende —")
    if not report["laufzeitende"]:
        lines.append("  (keine im Bestand)")
    for entry in report["laufzeitende"]:
        basis = ("" if entry["expiry_basis"] == "explizit"
                 else " [berechnet]")
        value = (f" · {entry['value']:,.0f} {entry['currency']}"
                 if entry["value"] else "")
        lines.append(f"  {entry['contract_end']}{basis} "
                     f"({entry['status']}) | {entry['buyer']}")
        lines.append(f"      {(entry['title'] or '')[:70]}")
        lines.append(f"      Auftragnehmer: {entry['winner'] or '?'}"
                     f"{value} · Rahmen: {entry['framework']}")
        if entry.get("renewal_note"):
            lines.append(f"      {entry['renewal_note'][:110]}")
    lines.append("")
    lines.append("— Watch-Liste: Vergabe vor über 3 Jahren, "
                 "Neuausschreibung wahrscheinlich —")
    if not report["watch"]:
        lines.append("  (keine im Bestand)")
    for entry in report["watch"]:
        lines.append(f"  vergeben {entry['award_date']} | {entry['buyer']}")
        lines.append(f"      {(entry['title'] or '')[:70]}")
        lines.append(f"      Auftragnehmer: {entry['winner'] or '?'} · "
                     f"Rahmen: {entry['framework']}")
    if report.get("undatiert"):
        lines.append("")
        lines.append(f"  ({report['undatiert']} Vergaben ohne jedes "
                     f"Datum — in keinem Abschnitt darstellbar)")
    return lines


def report_pdf(report: dict, path: str) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    styles = getSampleStyleSheet()
    small = styles["BodyText"]
    small.fontSize = 8
    story = [Paragraph("Auslaufende Vergaben & Rahmenvereinbarungen",
                       styles["Title"]),
             Paragraph(f"Stand: {report['generated'][:10]} · "
                       "berechnete Enddaten sind gekennzeichnet; die "
                       "Watch-Liste ist eine Heuristik (Vergabe vor über "
                       "3 Jahren, kein bekanntes Laufzeitende).",
                       styles["Italic"]),
             Spacer(1, 6 * mm)]

    def table(rows, headers):
        data = [headers] + rows
        t = Table(data, repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8e8e8")),
            ("FONTSIZE", (0, 0), (-1, -1), 7),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        return t

    # escape: reportlab's Paragraph parses a mini-markup and silently
    # drops anything that looks like an unknown tag — titles, buyers and
    # winners are third-party text
    rows = [[Paragraph(escape(str(c or "–")), small) for c in (
        f"{e['contract_end']}{'' if e['expiry_basis'] == 'explizit' else ' (ber.)'}"
        + (" + Option" if e.get("renewal_note") else ""),
        e["status"], e["buyer"], e["title"], e["winner"],
        f"{e['value']:,.0f} {e['currency']}" if e["value"] else "–",
        e["framework"])] for e in report["laufzeitende"]]
    story.append(Paragraph("Vergaben mit bekanntem Laufzeitende",
                           styles["Heading2"]))
    story.append(table(rows, ["Ende", "Status", "Auftraggeber",
                              "Gegenstand", "Auftragnehmer", "Wert",
                              "Rahmen"])
                 if rows else Paragraph("keine im Bestand", small))
    story.append(Spacer(1, 6 * mm))
    rows = [[Paragraph(escape(str(c or "–")), small) for c in (
        e["award_date"], e["buyer"], e["title"], e["winner"],
        e["framework"])] for e in report["watch"]]
    story.append(Paragraph("Watch-Liste", styles["Heading2"]))
    story.append(table(rows, ["Vergeben am", "Auftraggeber", "Gegenstand",
                              "Auftragnehmer", "Rahmen"])
                 if rows else Paragraph("keine im Bestand", small))
    SimpleDocTemplate(path, pagesize=A4).build(story)

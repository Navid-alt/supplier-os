"""Monthly KPI one-pager (brief M8: auto-generated monthly PDF) and the
monthly snapshot that archives it.

ONE page, German, deterministic reportlab: the month next to all-time
for every metric, targets and their status, the per-field accuracy row,
the win-rate trend, and every definition as a footnote — the page must
stand on its own in a pilot review. The footnote font steps down until
the page fits; a report that silently spills onto page two would hide
exactly the definitions that make its numbers evidence.

English edition (lang="en"): the same page with English labels,
definitions and section titles — every number is rendered by the same
formatter from the same computed values, so the two editions of a month
differ in text only."""

import io
from datetime import datetime, timezone
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.kpi import (
    DEFINITIONS,
    DEFINITIONS_EN,
    LABELS,
    LABELS_EN,
    PROVISIONAL,
    PROVISIONAL_NOTE,
    PROVISIONAL_NOTE_EN,
    REPORTED_FIELDS,
    TARGETS,
    VIENNA,
    all_time,
    check_lang,
    compute,
    load_trail,
    month_period,
    period_label,
)
from app.models import KpiSnapshot

FIELD_DE = {"dn": "DN", "pn": "PN", "werkstoff": "Werkstoff",
            "anschluss": "Anschluss", "medium": "Medium",
            "liefertermin": "Liefertermin", "temperatur": "Temperatur",
            "article_no": "Artikel", "unit_price": "Einzelpreis",
            "discount_pct": "Rabatt"}
FIELD_EN = {"dn": "DN", "pn": "PN", "werkstoff": "Material",
            "anschluss": "Connection", "medium": "Medium",
            "liefertermin": "Delivery date", "temperatur": "Temperature",
            "article_no": "Article", "unit_price": "Unit price",
            "discount_pct": "Discount"}
# every fixed text of the page, per language — the German column is the
# page as it always rendered (byte-identical output for lang="de")
TEXT = {
    "de": {
        "doc_title": "Kennzahlen {label}",
        "heading": "Kennzahlen-Bericht — {label}",
        "meta": "{company} · Stand {stand} · berechnet aus "
                "Ereignisprotokoll und Korrektur-Log",
        "col_metric": "Kennzahl", "col_overall": "Gesamt",
        "col_target": "Ziel / Status",
        "target": "Ziel", "no_data": "keine Daten", "met": "erreicht",
        "not_met": "nicht erreicht",
        "period": "Zeitraum", "overall": "Gesamt",
        "month": "Monat", "won_lost": "Gew./Verl.", "rate": "Quote",
        "halved": "halbiert", "not_halved": "noch nicht halbiert",
        "no_month": "kein Monatswert",
        "baseline": "Ausgangswert Zeit bis Angebot: {hours} h (Diagnose "
                    "vom {measured_on}, gesetzt von {actor}) — {verdict}.",
        "baseline_none": "Ausgangswert Zeit bis Angebot: nicht hinterlegt "
                         "— 'halbiert?' ist nicht beurteilbar.",
        "facts": "Entwurf ohne Erfassung: {no_touch} von {cohort} Anfragen "
                 "({in_progress} noch in Bearbeitung). Nachfass-Abdeckung: "
                 "{covered} von {due} fälligen Angeboten > {threshold} "
                 "({not_yet} noch nicht fällig). ",
        "accuracy": "Genauigkeit je Feld",
        "win_rate": "Gewinnquote je Monat",
        "definitions": "Definitionen",
        "filename": "Kennzahlen_{key}.pdf",
    },
    "en": {
        "doc_title": "KPIs {label}",
        "heading": "KPI report — {label}",
        "meta": "{company} · as of {stand} · computed from the event "
                "trail and the correction log",
        "col_metric": "Metric", "col_overall": "All time",
        "col_target": "Target / status",
        "target": "Target", "no_data": "no data", "met": "met",
        "not_met": "not met",
        "period": "Period", "overall": "All time",
        "month": "Month", "won_lost": "Won/Lost", "rate": "Rate",
        "halved": "halved", "not_halved": "not yet halved",
        "no_month": "no monthly value",
        "baseline": "Time-to-quote baseline: {hours} h (diagnostic of "
                    "{measured_on}, set by {actor}) — {verdict}.",
        "baseline_none": "Time-to-quote baseline: not on record — "
                         "'halved?' cannot be judged.",
        "facts": "Draft without manual capture: {no_touch} of {cohort} "
                 "inquiries ({in_progress} still in progress). Follow-up "
                 "coverage: {covered} of {due} due quotes > {threshold} "
                 "({not_yet} not yet due). ",
        "accuracy": "Accuracy per field",
        "win_rate": "Win rate per month",
        "definitions": "Definitions",
        "filename": "KPI_report_{key}.pdf",
    },
}
# metrics rendered in the main table, in reading order
ORDER = (
    "inquiries_received", "drafts_created", "acceptance_no_touch_pct",
    "time_to_quote_hours_median", "time_to_quote_vs_baseline_pct",
    "quotes_sent", "sent_value_eur", "won_value_eur", "win_rate_pct",
    "followup_coverage_pct", "touch_rate_pct", "auto_match_rate_pct",
    "clarification_rate_pct", "clarification_loop_hours_median",
    "corrections_total", "guardrail_alerts", "guardrail_catches",
    "eur_protected", "reply_proposal_agreement_pct",
)


def fmt(key: str, value) -> str:
    """German number rendering; '—' for 'no data', never 0."""
    if value is None:
        return "—"
    if key.endswith("_eur") or key.startswith("eur_"):
        text = f"{value:,.2f}".replace(",", "X").replace(".", ",") \
            .replace("X", ".")
        return f"{text} €"
    if isinstance(value, float):
        text = f"{value:,.1f}".replace(",", "X").replace(".", ",") \
            .replace("X", ".")
        return f"{text} %" if key.endswith("_pct") else text
    return f"{value:,}".replace(",", ".")


def target_status(key: str, value, lang: str = "de") -> str:
    target = TARGETS.get(key)
    if target is None:
        return ""
    text = TEXT[lang]
    goal = f"{text['target']} {target['op']} {target['value']} %"
    if value is None:
        return f"{goal} · {text['no_data']}"
    met = (value >= target["value"] if target["op"] == ">="
           else value <= target["value"])
    return f"{goal} · {text['met'] if met else text['not_met']}"


def field_keys(month: dict, overall: dict) -> list:
    """EVERY field the per-field details report, in their order: the
    fixed REPORTED_FIELDS, then any other corrected field of either
    period. A fixed list here dropped temperatur — its corrections
    counted in the touch rate on the same page while its accuracy
    column never appeared."""
    extra = set()
    for data in (month, overall):
        extra |= set(data["details"]["field_corrections"]["felder"])
    return list(REPORTED_FIELDS) + sorted(extra - set(REPORTED_FIELDS))


def _accuracy(data: dict, key: str):
    entry = data["felder"].get(key)
    if entry is not None:
        return entry["genauigkeit_pct"]
    # a field only the OTHER period corrected: none of this period's
    # positions was corrected on it — the same 100 % a REPORTED_FIELDS
    # row with zero corrections shows
    return 100.0 if data["positionen"] else None


def _field_table(month: dict, overall: dict, available: float,
                 lang: str = "de") -> Table:
    keys = field_keys(month, overall)
    text = TEXT[lang]
    names = FIELD_DE if lang == "de" else FIELD_EN
    rows = [[text["period"]] + [names.get(k, k) for k in keys]]
    for label, data in (
            (period_label(month["period"]["key"], lang),
             month["details"]["field_corrections"]),
            (text["overall"], overall["details"]["field_corrections"])):
        rows.append([f"{label} (n={data['positionen']})"]
                    + [fmt("x_pct", _accuracy(data, k)) for k in keys])
    # sized to the text and to the page: every column stays readable and
    # the row never runs off the right margin, however many fields
    padding = 2.0
    size = 7.0
    while True:
        widths = [max(stringWidth(str(row[i]), "Helvetica-Bold" if r == 0
                                  else "Helvetica", size)
                      for r, row in enumerate(rows)) + 2 * padding
                  for i in range(len(rows[0]))]
        value_width = max(widths[1:])
        widths = [widths[0]] + [value_width] * len(keys)
        if sum(widths) <= available or size <= 5.0:
            break
        size -= 0.25
    table = Table(rows, colWidths=widths)
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), size),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.black),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("LEFTPADDING", (0, 0), (-1, -1), padding),
        ("RIGHTPADDING", (0, 0), (-1, -1), padding),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]))
    return table


def _render(month: dict, overall: dict, footnote_size: float,
            lang: str = "de") -> tuple:
    text = TEXT[lang]
    labels = LABELS if lang == "de" else LABELS_EN
    definitions = DEFINITIONS if lang == "de" else DEFINITIONS_EN
    provisional_note = (PROVISIONAL_NOTE if lang == "de"
                        else PROVISIONAL_NOTE_EN)
    # the period label in the report's language whatever language the
    # payload was computed in — the numbers do not depend on it
    month_label = period_label(month["period"]["key"], lang)
    styles = getSampleStyleSheet()
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=7.5,
                           leading=9)
    foot = ParagraphStyle("foot", parent=styles["Normal"],
                          fontSize=footnote_size,
                          leading=footnote_size * 1.2,
                          textColor=colors.HexColor("#444444"))
    head = ParagraphStyle("head", parent=styles["Heading2"], fontSize=10,
                          leading=12, spaceAfter=1, spaceBefore=3)
    title = ParagraphStyle("title", parent=styles["Title"], fontSize=15,
                           leading=18, spaceAfter=2)
    buffer = io.BytesIO()
    pages = []
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, topMargin=12 * mm, bottomMargin=12 * mm,
        leftMargin=15 * mm, rightMargin=15 * mm,
        title=text["doc_title"].format(label=month_label))

    # plain-string cells: a Paragraph per cell adds leading to every row,
    # and the rows' height is what the definitions footnote pays for
    rows = [[text["col_metric"], month_label, text["col_overall"],
             text["col_target"]]]
    for key in ORDER:
        label = labels[key] + (" ¹" if key in PROVISIONAL else "")
        rows.append([label, fmt(key, month["metrics"].get(key)),
                     fmt(key, overall["metrics"].get(key)),
                     target_status(key, month["metrics"].get(key), lang)])
    table = Table(rows, colWidths=[70 * mm, 28 * mm, 28 * mm, 54 * mm])
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("LEADING", (0, 0), (-1, -1), 8.5),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.black),
        ("ALIGN", (1, 0), (2, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
         [colors.white, colors.HexColor("#f3f4f6")]),
    ]))

    field_table = _field_table(month, overall, doc.width, lang)

    trend = month["details"]["win_rate_trend"]
    trend_rows = [[text["month"]] + [t["monat"][2:].replace("-", "/")
                                     for t in trend],
                  [text["won_lost"]] + [f"{t['gewonnen']}/{t['verloren']}"
                                        for t in trend],
                  [text["rate"]] + [fmt("x_pct", t["quote_pct"])
                                    for t in trend]]
    trend_table = Table(trend_rows,
                        colWidths=[20 * mm] + [13.3 * mm] * len(trend))
    trend_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 6.5),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.black),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]))

    base = month["details"].get("time_to_quote_baseline")
    if base:
        verdict = {True: text["halved"], False: text["not_halved"],
                   None: text["no_month"]}[base.get("halbiert")]
        baseline_line = text["baseline"].format(
            hours=fmt("h", base["value_hours"]),
            measured_on=base["measured_on"], actor=escape(base["actor"]),
            verdict=verdict)
    else:
        baseline_line = text["baseline_none"]
    acc = month["details"]["acceptance"]
    cov = month["details"]["followup_coverage"]
    facts = text["facts"].format(
        no_touch=acc["ohne_eingriff"], cohort=acc["kohorte"],
        in_progress=acc["noch_in_bearbeitung"], covered=cov["abgedeckt"],
        due=cov["faellig"], threshold=fmt("x_eur", cov["schwelle_eur"]),
        not_yet=cov["noch_nicht_faellig"]) + baseline_line

    notes = [f"<b>{escape(labels[k])}</b>: {escape(definitions[k])}"
             for k in ORDER + ("field_corrections", "win_rate_trend")]
    stand = datetime.fromisoformat(month["computed_at"]).astimezone(VIENNA)
    story = [
        Paragraph(escape(text["heading"].format(label=month_label)), title),
        Paragraph(text["meta"].format(
            company=escape(settings.company_name),
            stand=stand.strftime("%d.%m.%Y %H:%M")), small),
        Spacer(1, 3 * mm),
        table,
        Spacer(1, 2 * mm),
        Paragraph(escape(facts), small),
        Paragraph(text["accuracy"], head),
        field_table,
        Paragraph(text["win_rate"], head),
        trend_table,
        Spacer(1, 2 * mm),
        Paragraph(f"¹ {escape(provisional_note)}.", small),
        Paragraph(text["definitions"], head),
    ] + [Paragraph(n, foot) for n in notes]

    def count(canvas, _doc):
        pages.append(canvas.getPageNumber())

    doc.build(story, onFirstPage=count, onLaterPages=count)
    return buffer.getvalue(), len(pages)


def build_kpi_report(month: dict, overall: dict, lang: str = "de") -> bytes:
    """month / overall = compute() results. Steps the footnote font down
    until everything fits on ONE page. lang = the page's text language;
    the numbers come from the payloads whatever language they carry."""
    lang = check_lang(lang)
    for size in (6.5, 6.0, 5.5, 5.0, 4.6):
        pdf, pages = _render(month, overall, size, lang)
        if pages == 1:
            return pdf
    return pdf  # still readable; the test pins that real data fits


def report_filename(month_key: str, lang: str = "de") -> str:
    return TEXT[check_lang(lang)]["filename"].format(key=month_key)


def report_for_month(session, month_key: str, now=None,
                     lang: str = "de") -> bytes:
    trail = load_trail(session)
    now = now or datetime.now(timezone.utc)
    return build_kpi_report(compute(trail, month_period(month_key), now=now),
                            compute(trail, all_time(), now=now), lang)


def take_monthly_snapshot(session, month_key: str, now=None):
    """One snapshot per completed calendar month, with its archived PDF.
    Returns (snapshot, created). Idempotent: an existing month is
    returned untouched (a retried chain job writes nothing twice); the
    partial unique index is the hard backstop against a racing twin.
    A month still running is refused — its snapshot would block the
    real one forever. Caller owns the commit."""
    from app import rawstore

    now = now or datetime.now(timezone.utc)
    period = month_period(month_key)
    if period.end > now:
        raise ValueError(f"Monat {period.key} ist noch nicht abgeschlossen")
    existing = _monthly(session, period)
    if existing is not None:
        return existing, False

    trail = load_trail(session)
    month = compute(trail, period, now=now)
    overall = compute(trail, all_time(), now=now)
    pdf = build_kpi_report(month, overall)
    # written pre-commit (the intake pattern): an orphan file on rollback
    # is harmless, a committed row without its file would not be
    target = rawstore.root() / "kpi" / f"kpi_bericht_{period.key}.pdf"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(pdf)
    snapshot = KpiSnapshot(
        kind="monthly", period_start=period.start, period_end=period.end,
        metrics={**month["metrics"], "details": month["details"]},
        report_ref=rawstore.relativize(target))
    try:
        with session.begin_nested():
            session.add(snapshot)
            session.flush()
    except IntegrityError:
        return _monthly(session, period), False
    return snapshot, True


def _monthly(session, period):
    return session.execute(
        select(KpiSnapshot).where(KpiSnapshot.kind == "monthly",
                                  KpiSnapshot.period_start == period.start)
    ).scalars().first()

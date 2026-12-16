"""KPIs computed from the audit trail and the correction log — the tables
that were designed on day one to be the metric source. NO separate
tracking code exists; if it isn't in an event or correction row (or an
INSERT-only record the pipeline already keeps: quote versions,
clarification rounds, outbound mail), it isn't a metric.

Every metric carries its DEFINITION string (formula + denominator),
shown in the UI and on the monthly PDF verbatim — a number nobody can
define is not evidence. Metrics whose definition is still provisional
are listed in PROVISIONAL and rendered with that mark.

Periods: a calendar month in Europe/Vienna ("2026-09") or all-time.
Each metric states WHICH event places an inquiry into the period (its
cohort) — e.g. time-to-quote by the month the quote went out, the
acceptance quota by the month the inquiry arrived.

Shape: load_trail() reads the rows once into plain records; compute()
is pure over them — every metric is testable on a constructed trail."""

import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select

from app.config import settings
from app.kpi_copy import (  # noqa: F401 — re-exported as part of app.kpi API
    DEFINITIONS,
    DEFINITIONS_EN,
    LABELS,
    LABELS_EN,
    LANGS,
    MONTHS_DE,
    MONTHS_EN,
    PROVISIONAL,
    PROVISIONAL_NOTE,
    PROVISIONAL_NOTE_EN,
    TARGETS,
    TOUCH_SOURCE_EN,
)
from app.models import (
    Clarification,
    Correction,
    Inquiry,
    InquiryEvent,
    KpiBaseline,
    KpiSnapshot,
    OutboundMessage,
    Position,
    Quote,
    QuoteLine,
)
from app.pricing import CENT
from app.quoting import PRICE_ALERT_KINDS
from app.time_utils import VIENNA

# the price alarms (margin floor, discount anomaly, deviation from the
# customer's discount history) — ONE list with quoting, which re-judges
# exactly these when an override changes a price; a kind added there
# counts here too instead of silently missing from the guardrail KPIs
GUARD_ALERTS = PRICE_ALERT_KINDS
BASELINE_METRICS = ("time_to_quote_hours_median",)
# the per-field report always lists these, corrected or not: a field with
# zero corrections IS a result (100 %), not a missing row
REPORTED_FIELDS = ("dn", "pn", "werkstoff", "anschluss", "medium",
                   "liefertermin", "temperatur", "article_no", "unit_price",
                   "discount_pct")


def check_lang(lang: str | None) -> str:
    """'de' (default) or 'en'; anything else is a caller error, never a
    silent fall-back to German."""
    value = (lang or "de").strip().lower()
    if value not in LANGS:
        raise ValueError(f"lang muss de oder en sein, nicht {lang!r}")
    return value


def period_label(key: str, lang: str = "de") -> str:
    """The period's display name: 'Gesamt' / 'All time', else the
    month name and year ('März 2026' / 'March 2026')."""
    if key == "all":
        return "Gesamt" if lang == "de" else "All time"
    year, month = (int(p) for p in key.split("-"))
    names = MONTHS_DE if lang == "de" else MONTHS_EN
    return f"{names[month - 1]} {year}"


def localize(data: dict, lang: str) -> dict:
    """The compute() payload with its TEXTS in `lang`. 'de' returns the
    payload untouched; 'en' swaps labels, definitions, the provisional
    note, the period labels and the first-touch source word. Numbers,
    keys and every other detail field are the same objects."""
    lang = check_lang(lang)
    if lang == "de":
        return data
    details = dict(data["details"])
    details["win_rate_trend"] = [
        {**entry, "label": period_label(entry["monat"], lang)}
        for entry in data["details"]["win_rate_trend"]]
    coverage = data["details"]["followup_coverage"]
    source = coverage.get("erster_kundenkontakt_quelle")
    if source is not None:
        details["followup_coverage"] = {
            **coverage,
            "erster_kundenkontakt_quelle": TOUCH_SOURCE_EN.get(source,
                                                               source)}
    return {
        **data,
        "period": {**data["period"],
                   "label": period_label(data["period"]["key"], lang)},
        "details": details,
        "definitions": DEFINITIONS_EN,
        "labels": LABELS_EN,
        "provisional_note": PROVISIONAL_NOTE_EN,
    }


# ------------------------------------------------------------- periods

@dataclass(frozen=True)
class Period:
    key: str                     # "2026-09" | "all"
    label: str
    start: datetime | None       # inclusive, tz-aware
    end: datetime | None         # exclusive, tz-aware

    def contains(self, ts: datetime | None) -> bool:
        if ts is None:
            return False
        if self.start is not None and ts < self.start:
            return False
        return not (self.end is not None and ts >= self.end)


def all_time() -> Period:
    return Period("all", "Gesamt", None, None)


def month_period(key: str) -> Period:
    try:
        year, month = (int(p) for p in key.split("-"))
        start = datetime(year, month, 1, tzinfo=VIENNA)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Zeitraum muss JJJJ-MM sein, nicht {key!r}") from exc
    if not 2000 <= year <= 2200:
        raise ValueError(f"Zeitraum außerhalb des gültigen Bereichs: {key}")
    nxt = (datetime(year + 1, 1, 1, tzinfo=VIENNA) if month == 12
           else datetime(year, month + 1, 1, tzinfo=VIENNA))
    return Period(f"{year:04d}-{month:02d}",
                  f"{MONTHS_DE[month - 1]} {year}",
                  start.astimezone(timezone.utc), nxt.astimezone(timezone.utc))


def parse_period(value: str | None) -> Period:
    if value is None or value in ("", "all"):
        return all_time()
    return month_period(value)


def month_key(ts: datetime) -> str:
    local = ts.astimezone(VIENNA)
    return f"{local.year:04d}-{local.month:02d}"


def shift_month(key: str, delta: int) -> str:
    year, month = (int(p) for p in key.split("-"))
    index = year * 12 + (month - 1) + delta
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def previous_month_key(now: datetime | None = None) -> str:
    return shift_month(month_key(now or datetime.now(timezone.utc)), -1)


# --------------------------------------------------------------- trail

@dataclass(frozen=True)
class Ev:
    inquiry_id: object
    from_state: str | None
    to_state: str
    actor: str
    at: datetime
    detail: dict | None = None


@dataclass(frozen=True)
class Corr:
    inquiry_id: object
    entity: str
    record_id: object
    field: str
    at: datetime
    # old == new: the reviewer re-submitted the stored value — the way an
    # "Unsicher erkannt" reading is CONFIRMED (review.edit_spec). The log
    # keeps the row (audit, and the revision pass reads it), but it is no
    # correction: counting it made every confirmed correct reading an
    # extraction error in touch rate, per-field accuracy and totals
    confirmed: bool = False


@dataclass(frozen=True)
class Line:
    line_id: object
    position_id: object
    line_total: Decimal
    alerts: tuple = ()           # alert kinds on this line


@dataclass(frozen=True)
class QuoteVersion:
    inquiry_id: object
    version: int
    total_net: Decimal | None
    lines: tuple = ()


@dataclass(frozen=True)
class ClarDraft:
    inquiry_id: object
    at: datetime


@dataclass(frozen=True)
class Outbound:
    inquiry_id: object
    message_id: str
    recipient: str | None
    at: datetime
    clarification: bool = False


@dataclass(frozen=True)
class Baseline:
    value_hours: Decimal
    measured_on: date
    actor: str
    set_at: datetime
    note: str | None = None


@dataclass
class Trail:
    events: list = field(default_factory=list)
    corrections: list = field(default_factory=list)
    quotes: list = field(default_factory=list)
    clarifications: list = field(default_factory=list)
    outbound: list = field(default_factory=list)
    positions: dict = field(default_factory=dict)   # inquiry -> count
    statuses: dict = field(default_factory=dict)    # inquiry -> status
    baseline: Baseline | None = None
    # clarification id (str) -> sent_at (None = not mailed yet): a round
    # the REVIEWER asks moves the inquiry at request time, before any
    # text exists; its loop starts when the mail actually went out
    clar_sent: dict = field(default_factory=dict)


def current_baseline(session, metric="time_to_quote_hours_median"):
    return session.execute(
        select(KpiBaseline).where(KpiBaseline.metric == metric)
        .order_by(KpiBaseline.created_at.desc(), KpiBaseline.id.desc())
    ).scalars().first()


def is_confirmation(row) -> bool:
    """The recorded fact (correction.confirmed). Rows written before the
    column carry it only in their values while those exist; once the
    DSGVO scrub has blanked them (None == None) it is unknown and the row
    counts as a correction — the KPIs never gain accuracy from a scrub."""
    if row.confirmed is not None:
        return row.confirmed
    if row.redacted_at is None:
        return row.old_value == row.new_value
    return False


def load_trail(session) -> Trail:
    events = [Ev(*row) for row in session.execute(
        select(InquiryEvent.inquiry_id, InquiryEvent.from_state,
               InquiryEvent.to_state, InquiryEvent.actor,
               InquiryEvent.created_at, InquiryEvent.detail)
        .order_by(InquiryEvent.created_at, InquiryEvent.id))]
    corrections = [
        Corr(row.inquiry_id, row.entity, row.record_id, row.field,
             row.created_at, confirmed=is_confirmation(row))
        for row in session.execute(
            select(Correction.inquiry_id, Correction.entity,
                   Correction.record_id, Correction.field,
                   Correction.created_at, Correction.old_value,
                   Correction.new_value, Correction.confirmed,
                   Correction.redacted_at))]
    lines_by_quote: dict = {}
    for line in session.execute(select(
            QuoteLine.quote_id, QuoteLine.id, QuoteLine.position_id,
            QuoteLine.line_total, QuoteLine.applied_rules)):
        kinds = tuple(a.get("kind") for a in
                      ((line.applied_rules or {}).get("alerts") or [])
                      if isinstance(a, dict))
        lines_by_quote.setdefault(line.quote_id, []).append(
            Line(line.id, line.position_id, line.line_total, kinds))
    quotes = [
        QuoteVersion(q_inquiry_id, q_version, q_total_net,
                     tuple(lines_by_quote.get(q_id, ())))
        for q_id, q_inquiry_id, q_version, q_total_net in session.execute(
            select(Quote.id, Quote.inquiry_id, Quote.version, Quote.total_net)
        )
    ]
    clarifications: list[ClarDraft] = []
    clar_sent: dict = {}
    for cid, c_inquiry_id, c_created_at, c_sent_at in session.execute(
        select(
            Clarification.id,
            Clarification.inquiry_id,
            Clarification.created_at,
            Clarification.sent_at,
        )
    ):
        clarifications.append(ClarDraft(c_inquiry_id, c_created_at))
        clar_sent[str(cid)] = c_sent_at
    outbound = [
        Outbound(o_inquiry_id, o_msg_id, o_recipient, o_sent_at,
                 o_clar_id is not None)
        for o_inquiry_id, o_msg_id, o_recipient, o_sent_at, o_clar_id in (
            session.execute(
                select(
                    OutboundMessage.inquiry_id,
                    OutboundMessage.message_id_header,
                    OutboundMessage.recipient,
                    OutboundMessage.sent_at,
                    OutboundMessage.clarification_id,
                )
            )
        )
    ]
    positions = dict(session.execute(
        select(Position.inquiry_id, func.count())
        .group_by(Position.inquiry_id)).all())
    statuses = dict(session.execute(select(Inquiry.id, Inquiry.status)).all())
    row = current_baseline(session)
    baseline = (Baseline(row.value, row.measured_on, row.actor,
                         row.created_at, row.note) if row else None)
    return Trail(events, corrections, quotes, clarifications, outbound,
                 positions, statuses, baseline, clar_sent)


# ------------------------------------------------------------- helpers

def _pct(numerator, denominator):
    return round(numerator / denominator * 100, 1) if denominator else None


def _median_hours(durations):
    return round(statistics.median(durations), 2) if durations else None


def _eur(value: Decimal) -> float:
    # money stays Decimal through every sum; float only at the JSON edge
    return float(Decimal(value).quantize(CENT))


def _transitions(trail: Trail) -> list[Ev]:
    """State MOVES only. Same-state rows are evidence events (unhandled
    reply, reply classification) and must never count as reaching a
    state."""
    return [e for e in trail.events
            if e.from_state is None or e.from_state != e.to_state]


class _Index:
    """Per-inquiry first-arrival times, built once per compute()."""

    def __init__(self, trail: Trail):
        self.genesis: dict[Any, Any] = {}
        self.first: dict[Any, Any] = {}
        self.first_sent_event: dict[Any, Any] = {}
        self.by_inquiry: dict[Any, Any] = {}
        self.clar_sent = trail.clar_sent
        for e in _transitions(trail):
            self.by_inquiry.setdefault(e.inquiry_id, []).append(e)
            if e.from_state is None:
                self.genesis.setdefault(e.inquiry_id, e.at)
            self.first.setdefault(e.inquiry_id, {}).setdefault(
                e.to_state, e.at)
            if e.to_state == "sent":
                self.first_sent_event.setdefault(e.inquiry_id, e)
        self.quotes: dict = {}
        for q in trail.quotes:
            self.quotes.setdefault(q.inquiry_id, []).append(q)
        for versions in self.quotes.values():
            versions.sort(key=lambda q: q.version)
        self.corrections: dict = {}
        for c in trail.corrections:
            self.corrections.setdefault(c.inquiry_id, []).append(c)
        self.clar_first: dict = {}
        for c in trail.clarifications:
            prev = self.clar_first.get(c.inquiry_id)
            if prev is None or c.at < prev:
                self.clar_first[c.inquiry_id] = c.at

    def reached(self, inquiry_id, state):
        return self.first.get(inquiry_id, {}).get(state)

    def latest_quote(self, inquiry_id):
        versions = self.quotes.get(inquiry_id)
        return versions[-1] if versions else None

    def sent_version(self, inquiry_id):
        """The version the FIRST send carried (recorded in the event)."""
        event = self.first_sent_event.get(inquiry_id)
        wanted = (event.detail or {}).get("quote_version") if event else None
        versions = self.quotes.get(inquiry_id, [])
        if wanted is not None:
            return next((q for q in versions if q.version == wanted), None)
        return versions[-1] if versions else None


# ------------------------------------------------------------- metrics

def _acceptance(trail, ix, period):
    cohort = [i for i, at in ix.genesis.items() if period.contains(at)]
    reached = no_touch = touched = in_progress = 0
    in_flight = {"received", "parsing", "extracting", "gap_check",
                 "matching", "pricing"}
    for iid in cohort:
        candidates = [t for t in (ix.reached(iid, "in_review"),
                                  ix.clar_first.get(iid)) if t is not None]
        if not candidates:
            if trail.statuses.get(iid) in in_flight:
                in_progress += 1
            continue
        first_draft = min(candidates)
        reached += 1
        if any(c.at < first_draft and not c.confirmed
               for c in ix.corrections.get(iid, [])):
            touched += 1
        else:
            no_touch += 1
    detail = {"kohorte": len(cohort), "entwurf_erreicht": reached,
              "ohne_eingriff": no_touch, "eingriff_vor_entwurf": touched,
              "noch_in_bearbeitung": in_progress,
              "nicht_erreicht": len(cohort) - reached}
    return _pct(no_touch, len(cohort)), detail


def _time_to_quote(ix, period):
    durations = [
        (event.at - ix.genesis[iid]).total_seconds() / 3600
        for iid, event in ix.first_sent_event.items()
        if period.contains(event.at) and iid in ix.genesis]
    return _median_hours(durations), len(durations)


def _baseline(trail, current_hours):
    base = trail.baseline
    if base is None:
        return None, None
    value = float(base.value_hours)
    ratio = (round(current_hours / value * 100, 1)
             if current_hours is not None else None)
    detail = {"value_hours": value,
              "measured_on": base.measured_on.isoformat(),
              "actor": base.actor, "set_at": base.set_at.isoformat(),
              "note": base.note, "current_hours": current_hours,
              "halbiert": (None if current_hours is None
                           else current_hours <= value / 2)}
    return ratio, detail


def _outcomes(ix, period):
    won = lost = 0
    for reached in ix.first.values():
        if period.contains(reached.get("won")):
            won += 1
        if period.contains(reached.get("lost")):
            lost += 1
    return won, lost


def _values(trail, ix, period):
    sent_value = won_value = Decimal(0)
    for iid, event in ix.first_sent_event.items():
        quote = ix.latest_quote(iid)
        if quote is None or quote.total_net is None:
            continue
        if (period.contains(event.at)
                and trail.statuses.get(iid) in ("sent", "won", "lost")):
            sent_value += quote.total_net
    for iid, reached in ix.first.items():
        quote = ix.latest_quote(iid)
        if (period.contains(reached.get("won")) and quote is not None
                and quote.total_net is not None):
            won_value += quote.total_net
    return sent_value, won_value


def _reviewed_cohort(ix, period):
    return {iid for iid, reached in ix.first.items()
            if period.contains(reached.get("in_review"))}


def _touch_rate(trail, ix, cohort):
    total = sum(trail.positions.get(i, 0) for i in cohort)
    corrected = {c.record_id for i in cohort
                 for c in ix.corrections.get(i, [])
                 # "match" corrections carry record_id = the POSITION's id
                 # (review.choose_match): fixing a wrongly matched article
                 # HAS corrected that position; a confirmation has not
                 if c.entity in ("position", "match") and not c.confirmed}
    return _pct(len(corrected), total)


def _field_corrections(trail, ix, cohort):
    positions = sum(trail.positions.get(i, 0) for i in cohort)
    line_position = {line.line_id: line.position_id
                     for i in cohort for q in ix.quotes.get(i, [])
                     for line in q.lines}
    per_field: dict = {}
    confirmed: dict = {}
    texts: dict = {}
    for iid in cohort:
        for c in ix.corrections.get(iid, []):
            if c.confirmed:
                # the stored value re-submitted unchanged: a reading the
                # reviewer CONFIRMED, reported next to the corrections
                if c.entity in ("position", "match"):
                    key = "article_no" if c.entity == "match" else c.field
                    confirmed.setdefault(key, set()).add(c.record_id)
                continue
            if c.entity == "position":
                key, record = c.field, c.record_id
            elif c.entity == "match":
                key, record = "article_no", c.record_id
            elif c.entity == "quote_line":
                # every revision is a new line row: map back to the
                # position so two overrides on one line count once
                key, record = c.field, line_position.get(
                    c.record_id, c.record_id)
            else:
                name = f"{c.entity}.{c.field}"
                texts[name] = texts.get(name, 0) + 1
                continue
            per_field.setdefault(key, set()).add(record)
    fields = {}
    for key in list(REPORTED_FIELDS) + sorted(
            (set(per_field) | set(confirmed)) - set(REPORTED_FIELDS)):
        corrected = len(per_field.get(key, ()))
        rate = _pct(corrected, positions)
        fields[key] = {
            "korrigiert": corrected,
            "bestaetigt": len(confirmed.get(key, set())
                              - per_field.get(key, set())),
            "quote_pct": rate,
            "genauigkeit_pct": (round(100 - rate, 1)
                                if rate is not None else None),
            "art": ("preis" if key in ("unit_price", "discount_pct")
                    else "erfassung")}
    return {"positionen": positions, "felder": fields, "texte": texts}


def _auto_match(trail, period):
    counts = {"auto": 0, "open": 0, "unmatched": 0}
    for e in _transitions(trail):
        if (e.to_state == "pricing" and e.detail
                and period.contains(e.at)):
            counts["auto"] += e.detail.get("auto_matched", 0)
            counts["open"] += e.detail.get("open_choice", 0)
            counts["unmatched"] += e.detail.get("unmatched", 0)
    return _pct(counts["auto"], sum(counts.values()))


def _clarification_rate(ix, period):
    cohort = {iid for iid, reached in ix.first.items()
              if period.contains(reached.get("gap_check"))}
    clarified = {iid for iid in cohort if iid in ix.clar_first}
    return _pct(len(clarified), len(cohort))


def _clarification_loop(ix, period):
    durations, rounds = [], 0
    for events in ix.by_inquiry.values():
        pending, resumed = None, False
        for e in events:
            if (e.to_state == "awaiting_clarification"
                    and (e.detail or {}).get("clarification_round")):
                sent_at = e.at
                if (e.detail or {}).get("reviewer_request"):
                    # the reviewer's transition happens at REQUEST time
                    # (review.request_clarification); the mail follows
                    # after drafting + approval, or never. The round
                    # counts — and its clock starts — at the actual send
                    sent_at = ix.clar_sent.get(
                        str(e.detail.get("clarification_id")))
                    if sent_at is None:
                        pending, resumed = None, False
                        continue
                pending, resumed = sent_at, False
                if period.contains(sent_at):
                    rounds += 1
            elif (pending is not None and e.from_state
                  == "awaiting_clarification" and e.to_state == "extracting"):
                resumed = True
            elif (pending is not None and resumed
                  and e.from_state == "extracting"
                  and e.to_state == "gap_check"):
                if period.contains(pending):
                    durations.append((e.at - pending).total_seconds() / 3600)
                pending, resumed = None, False
    return _median_hours(durations), {"runden": rounds,
                                      "beantwortet": len(durations)}


def _followup_coverage(trail, ix, period, now, threshold: Decimal,
                       first_touch_days: int):
    outbound: dict = {}
    for o in trail.outbound:
        outbound.setdefault(o.inquiry_id, []).append(o)
    due_n = covered = by_touch = by_outcome = not_yet = 0
    open_ids = []
    for iid, event in ix.first_sent_event.items():
        if not period.contains(event.at):
            continue
        quote = ix.sent_version(iid)
        if quote is None or quote.total_net is None \
                or quote.total_net <= threshold:
            continue
        due = event.at + timedelta(days=first_touch_days)
        if now < due:
            # not due yet, covered or not ("Noch nicht fällige zählen
            # nicht"): counting only the already-covered ones inflated
            # the rate, and the monthly snapshot froze the inflated value
            not_yet += 1
            continue
        quote_mail = (event.detail or {}).get("outbound_message_id")
        mails = outbound.get(iid, [])
        recipient = next((o.recipient for o in mails
                          if o.message_id == quote_mail), None)
        touched = any(
            o.at > event.at and not o.clarification
            and o.message_id != quote_mail
            and (recipient is None or o.recipient == recipient)
            for o in mails)
        decided = [t for t in (ix.reached(iid, "won"),
                               ix.reached(iid, "lost")) if t is not None]
        early_outcome = any(t < due for t in decided)
        due_n += 1
        if touched or early_outcome:
            covered += 1
            by_touch += touched
            by_outcome += (early_outcome and not touched)
        else:
            open_ids.append(str(iid))
    detail = {"schwelle_eur": float(threshold),
              "erster_kundenkontakt_tag": first_touch_days,
              "faellig": due_n, "abgedeckt": covered,
              "per_kunden_mail": by_touch, "per_ergebnis": by_outcome,
              "noch_nicht_faellig": not_yet,
              "offen": sorted(open_ids)[:20]}
    return _pct(covered, due_n), detail


def _guardrails(ix, period):
    alerts = catches = 0
    protected = Decimal(0)
    for iid, event in ix.first_sent_event.items():
        if not period.contains(event.at):
            continue
        sent = ix.sent_version(iid)
        if sent is None:
            continue
        history = [q for q in ix.quotes.get(iid, [])
                   if q.version <= sent.version]
        for line in sent.lines:
            alerted = next(
                (old for q in history for old in q.lines
                 if old.position_id == line.position_id
                 and any(k in GUARD_ALERTS for k in old.alerts)), None)
            if alerted is None:
                continue
            alerts += 1
            if line.line_total > alerted.line_total:
                catches += 1
                protected += line.line_total - alerted.line_total
    return alerts, catches, protected


def _reply_proposals(trail, ix, period):
    counts = {"won": 0, "lost": 0, "unklar": 0, "ohne_ergebnis": 0}
    decided = agreed = 0
    for e in trail.events:
        entry = (e.detail or {}).get("reply_classification")
        if not entry or not period.contains(e.at):
            continue
        proposal = entry.get("proposal")
        counts[proposal if proposal in counts else "ohne_ergebnis"] += 1
        if proposal not in ("won", "lost"):
            continue
        outcomes = []
        for state in ("won", "lost"):
            at = ix.reached(e.inquiry_id, state)
            if at is not None and at >= e.at:
                outcomes.append((at, state))
        if outcomes:
            decided += 1
            agreed += min(outcomes)[1] == proposal
    return _pct(agreed, decided), {**counts, "entschieden": decided,
                                   "bestaetigt": agreed}


def _win_rate_trend(ix, period, now):
    end_key = period.key if period.key != "all" else month_key(now)
    months = [shift_month(end_key, -k) for k in range(11, -1, -1)]
    tally = {m: [0, 0] for m in months}
    for reached in ix.first.values():
        for slot, state in ((0, "won"), (1, "lost")):
            at = reached.get(state)
            if at is not None and month_key(at) in tally:
                tally[month_key(at)][slot] += 1
    return [{"monat": m, "label": month_period(m).label,
             "gewonnen": won, "verloren": lost,
             "quote_pct": _pct(won, won + lost)}
            for m, (won, lost) in tally.items()]


def available_periods(trail: Trail, now: datetime, cap: int = 36):
    """Months with data, newest first (the UI's period selector)."""
    starts = [e.at for e in trail.events if e.from_state is None]
    if not starts:
        return [month_key(now)]
    key, first = month_key(now), month_key(min(starts))
    out: list[str] = []
    while key >= first and len(out) < cap:
        out.append(key)
        key = shift_month(key, -1)
    return out


def compute(trail: Trail, period: Period | None = None, *,
            now: datetime | None = None,
            followup_min_value_eur=None,
            first_touch_days: int | None = None,
            lang: str = "de") -> dict:
    """lang: the payload's TEXT language (labels, definitions, period
    labels) — the numbers are computed once, identically, and 'de'
    is exactly the payload this function always returned."""
    lang = check_lang(lang)
    period = period or all_time()
    now = now or datetime.now(timezone.utc)
    threshold = Decimal(str(settings.kpi_followup_min_value_eur
                            if followup_min_value_eur is None
                            else followup_min_value_eur))
    if first_touch_days is None:
        from app.followups import first_customer_touch
        touch_day, touch_source = first_customer_touch()
    else:
        touch_day, touch_source = first_touch_days, "Aufruf"
    ix = _Index(trail)

    acceptance, acceptance_detail = _acceptance(trail, ix, period)
    ttq, ttq_n = _time_to_quote(ix, period)
    vs_baseline, baseline_detail = _baseline(trail, ttq)
    won, lost = _outcomes(ix, period)
    sent_value, won_value = _values(trail, ix, period)
    reviewed = _reviewed_cohort(ix, period)
    loop, loop_detail = _clarification_loop(ix, period)
    coverage, coverage_detail = _followup_coverage(
        trail, ix, period, now, threshold, touch_day)
    coverage_detail["erster_kundenkontakt_quelle"] = touch_source
    g_alerts, g_catches, g_protected = _guardrails(ix, period)
    agreement, proposals_detail = _reply_proposals(trail, ix, period)
    quote_drafts = sum(
        1 for e in _transitions(trail)
        if e.from_state == "pricing" and e.to_state == "in_review"
        and period.contains(e.at))
    clar_drafts = sum(1 for c in trail.clarifications
                      if period.contains(c.at))

    metrics = {
        "inquiries_received": sum(1 for at in ix.genesis.values()
                                  if period.contains(at)),
        "drafts_created": quote_drafts + clar_drafts,
        "acceptance_no_touch_pct": acceptance,
        "time_to_quote_hours_median": ttq,
        "time_to_quote_vs_baseline_pct": vs_baseline,
        "quotes_sent": sum(1 for e in ix.first_sent_event.values()
                           if period.contains(e.at)),
        "win_rate_pct": _pct(won, won + lost),
        "sent_value_eur": _eur(sent_value),
        "won_value_eur": _eur(won_value),
        "followup_coverage_pct": coverage,
        "touch_rate_pct": _touch_rate(trail, ix, reviewed),
        "auto_match_rate_pct": _auto_match(trail, period),
        "clarification_rate_pct": _clarification_rate(ix, period),
        "clarification_loop_hours_median": loop,
        "corrections_total": sum(1 for c in trail.corrections
                                 if period.contains(c.at)
                                 and not c.confirmed),
        "guardrail_alerts": g_alerts,
        "guardrail_catches": g_catches,
        "eur_protected": _eur(g_protected),
        "reply_proposal_agreement_pct": agreement,
    }
    details = {
        "acceptance": acceptance_detail,
        "time_to_quote_baseline": {**(baseline_detail or {}),
                                   "n": ttq_n} if baseline_detail
        else None,
        "drafts": {"angebotsentwuerfe": quote_drafts,
                   "rueckfrageentwuerfe": clar_drafts},
        "followup_coverage": coverage_detail,
        "field_corrections": _field_corrections(trail, ix, reviewed),
        "clarification_loop": loop_detail,
        "reply_proposals": proposals_detail,
        "win_rate_trend": _win_rate_trend(ix, period, now),
    }
    return localize({
        "period": {"key": period.key, "label": period.label,
                   "start": period.start.isoformat() if period.start
                   else None,
                   "end": period.end.isoformat() if period.end else None},
        "metrics": metrics,
        "details": details,
        "definitions": DEFINITIONS,
        "labels": LABELS,
        "targets": TARGETS,
        "provisional": list(PROVISIONAL),
        "provisional_note": PROVISIONAL_NOTE,
        "available_periods": available_periods(trail, now),
        "computed_at": now.isoformat(),
    }, lang)


def compute_kpis(session, period: str | Period | None = None, *,
                 now: datetime | None = None, lang: str = "de") -> dict:
    if not isinstance(period, Period):
        period = parse_period(period)
    return compute(load_trail(session), period, now=now, lang=lang)


# ----------------------------------------------------------- baseline

def set_baseline(session, *, value_hours, measured_on: date, actor: str,
                 note: str | None = None,
                 metric: str = "time_to_quote_hours_median") -> KpiBaseline:
    """INSERT-only: the new row supersedes; the old ones stay as the
    audit trail. Caller owns the commit."""
    if metric not in BASELINE_METRICS:
        raise ValueError(f"kein Ausgangswert für {metric!r} vorgesehen")
    value = Decimal(str(value_hours)).quantize(CENT, ROUND_HALF_UP)
    if value <= 0:
        raise ValueError("Ausgangswert muss mindestens 0,01 Stunden sein")
    row = KpiBaseline(metric=metric, value=value, measured_on=measured_on,
                      note=(note or None), actor=actor)
    session.add(row)
    session.flush()
    return row


def baseline_history(session, metric="time_to_quote_hours_median"):
    return [{"value_hours": float(r.value),
             "measured_on": r.measured_on.isoformat(),
             "note": r.note, "actor": r.actor,
             "set_at": r.created_at.isoformat()}
            for r in session.execute(
                select(KpiBaseline).where(KpiBaseline.metric == metric)
                .order_by(KpiBaseline.created_at.desc(),
                          KpiBaseline.id.desc())).scalars()]


# ----------------------------------------------------------- snapshots

def take_snapshot(session) -> KpiSnapshot:
    """The weekly CUMULATIVE snapshot (period = first inquiry ever up to
    now) — kept as it was; calendar months are take_monthly_snapshot."""
    data = compute_kpis(session)
    earliest = session.execute(
        select(func.min(Inquiry.created_at))).scalar()
    snapshot = KpiSnapshot(
        period_start=earliest or datetime.now(timezone.utc),
        period_end=datetime.now(timezone.utc),
        metrics=data["metrics"], kind="cumulative")
    session.add(snapshot)
    session.flush()
    return snapshot

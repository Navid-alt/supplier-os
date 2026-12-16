"""Follow-up touches after a quote goes out — TEMPLATES, not LLM (ratified
2026-07-23): a follow-up is two polite sentences, not a comprehension
problem, and the architecture's promise of exactly three LLM points stays
intact.

Cadence (default configuration): D3 = INTERNAL
reminder to the salesperson, D5 + D12 = customer follow-ups, D20 =
INTERNAL escalation to the Vertriebsleiter. Customer touches pass the
human gate (drafted -> one-click approval -> sent). Internal touches are
an in-app item plus an optional staff mail that can never reach the
customer. The chain auto-cancels the moment anything happens (customer
reply, won/lost, rejection)."""

import logging
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.config import settings
from app.customer_language import customer_language, fmt_date, fmt_money
from app.models import (
    FOLLOWUP_KINDS,
    FollowUp,
    InboundMessage,
    Inquiry,
    InquiryEvent,
    Quote,
)
from app.state_machine import WORKER_ACTOR_PREFIX
from app.time_utils import VIENNA

logger = logging.getLogger(__name__)

CUSTOMER, REMINDER, ESCALATION = "customer", "reminder", "escalation"
INTERNAL_KINDS = frozenset({REMINDER, ESCALATION})

# Customer touches, keyed by their ORDINAL among the chain's customer
# touches — not by touch_no, since the internal D3 reminder precedes the
# first customer mail. Escalating gently: friendly nudge -> concrete
# question -> availability angle. The old fourth text (we "take the quote
# out of active follow-up") is gone: at D20 the Vertriebsleiter decides,
# the customer gets no closing-the-file mail. {datum} = quote date,
# {summe} = net total. Per customer language (app.customer_language):
# an 'en' inquiry gets the English set, equivalent in tone and length,
# ordinal for ordinal; the German texts are the reference.
CUSTOMER_TEMPLATES = {
    "de": {
        1: ("Sehr geehrte Damen und Herren,\n\n"
            "wir möchten kurz nachfragen, ob Sie unser Angebot vom {datum} "
            "erreicht hat und ob noch Fragen offen sind. Gerne stehen wir "
            "für Rückfragen zur Verfügung."),
        2: ("Sehr geehrte Damen und Herren,\n\n"
            "dürfen wir nachfragen, wie Sie unser Angebot vom {datum} über "
            "{summe} EUR netto beurteilen? Falls einzelne Positionen "
            "anzupassen sind, melden Sie sich gerne — wir aktualisieren "
            "das Angebot kurzfristig."),
        3: ("Sehr geehrte Damen und Herren,\n\n"
            "zu unserem Angebot vom {datum}: die angebotenen Artikel sind "
            "aktuell verfügbar. Sollte sich Ihr Bedarf zeitlich verschoben "
            "haben, geben Sie uns gerne ein kurzes Signal — wir halten die "
            "Positionen dann im Blick."),
    },
    "en": {
        1: ("Dear Sir or Madam,\n\n"
            "We would like to ask whether our quotation of {datum} has "
            "reached you and whether any questions remain open. We are "
            "happy to help with any queries."),
        2: ("Dear Sir or Madam,\n\n"
            "May we ask how you assess our quotation of {datum} for "
            "{summe} EUR net? Should individual items need adjusting, "
            "please let us know — we will update the quotation promptly."),
        3: ("Dear Sir or Madam,\n\n"
            "Regarding our quotation of {datum}: the items offered are "
            "currently available. Should your requirement have shifted "
            "in time, a short note is welcome — we will then keep the "
            "items in view."),
    },
}
# subject of a customer follow-up mail, per language
CUSTOMER_SUBJECTS = {"de": "Nachfrage zu unserem Angebot",
                     "en": "Follow-up on our quotation"}


def customer_touch_count() -> int:
    """How many customer touches have a written text — the German set
    is the reference, the English set mirrors it ordinal for ordinal."""
    return len(CUSTOMER_TEMPLATES["de"])


def customer_subject(inquiry: Inquiry) -> str:
    return CUSTOMER_SUBJECTS[customer_language(inquiry)]

INTERNAL_SUBJECTS = {
    REMINDER: "Nachfassen fällig: Angebot an {kunde}",
    ESCALATION: "Eskalation: Angebot an {kunde} ohne Rückmeldung",
}
INTERNAL_TEXTS = {
    REMINDER: (
        "Interne Erinnerung — diese Nachricht geht nicht an den Kunden.\n\n"
        "Das Angebot v{version} vom {datum} über {summe} EUR netto an "
        "{kunde} ist seit {tage} Tagen ohne Rückmeldung. Ein kurzer Anruf "
        "beim Kunden bietet sich jetzt an.\n\n"
        "Vorgang: {link}"),
    ESCALATION: (
        "Interne Eskalation — diese Nachricht geht nicht an den Kunden.\n\n"
        "Das Angebot v{version} vom {datum} über {summe} EUR netto an "
        "{kunde} ist seit {tage} Tagen ohne Rückmeldung; die "
        "Kunden-Nachfassungen sind ausgeschöpft. Bitte entscheiden: "
        "persönlich nachfassen oder das Ergebnis im System erfassen.\n\n"
        "Vorgang: {link}"),
}

# Per-kind status graph, the follow-up sibling of state_machine.ALLOWED
# (tests pin its properties). A customer mail reaches 'sent' ONLY through
# 'approved' — the human gate. Internal touches can never enter the
# approval path, so no code path can mail one to the customer.
EDGES = {
    CUSTOMER: {
        "scheduled": {"drafted", "cancelled"},
        "drafted": {"approved", "cancelled"},
        # -> drafted: approval withdrawn because the queue was down
        "approved": {"sending", "drafted", "cancelled"},
        # -> approved: provably nothing left the box (connect failed)
        "sending": {"sent", "approved"},
        "sent": set(),
        "cancelled": set(),
    },
    "internal": {
        "scheduled": {"sending", "due", "done", "cancelled"},
        # -> scheduled: connect failed, released for the retry;
        # -> done: a human acknowledged the item (also resolves an
        # unknown delivery — nothing is ever re-sent from 'done')
        "sending": {"due", "scheduled", "done"},
        "due": {"done", "cancelled"},
        "done": set(),
        "cancelled": set(),
    },
}

# killed when the customer speaks or the deal decides. 'sending' never is:
# one delivery attempt with an unknown outcome is for a human to resolve.
PENDING = {
    CUSTOMER: ("scheduled", "drafted", "approved"),
    "internal": ("scheduled", "due"),
}
# a chain with any of these left is not exhausted
LIVE = ("scheduled", "drafted", "approved", "sending")

# a scheduled touch this far past its due time never ran (queue outage,
# lost job): surfaced in the worklist instead of silently missing
OVERDUE_SLACK = timedelta(hours=1)


class IllegalFollowUpMove(Exception):
    pass


def _graph(kind: str | None) -> dict:
    return EDGES["internal" if kind in INTERNAL_KINDS else CUSTOMER]


def pending_statuses(kind: str | None) -> tuple:
    return PENDING["internal" if kind in INTERNAL_KINDS else CUSTOMER]


def move(followup: FollowUp, to_status: str) -> FollowUp:
    """The only way a touch changes status — validated against its kind's
    graph, like transition() for inquiries."""
    if to_status not in _graph(followup.kind).get(followup.status, set()):
        raise IllegalFollowUpMove(
            f"follow-up {followup.id} ({followup.kind or CUSTOMER}): "
            f"{followup.status} -> {to_status} is not allowed")
    followup.status = to_status
    return followup


def is_internal(followup: FollowUp) -> bool:
    return followup.kind in INTERNAL_KINDS


def cadence_plan() -> list[tuple[int, str]]:
    """(days, kind) per touch, from the two parallel config lists, in day
    order. Never raises: it runs inside the quote send, after the SMTP
    hand-over, where an exception would roll back the send's bookkeeping.
    Days without a kind, unknown kinds and customer touches beyond the
    written templates are DROPPED, never improvised — a missing text used
    to fall back to the first nudge."""
    raw_days = [d.strip() for d in settings.followup_cadence_days.split(",")]
    kinds = [k.strip().lower()
             for k in settings.followup_cadence_kinds.split(",")]
    if len([d for d in raw_days if d]) != len([k for k in kinds if k]):
        logger.warning(
            "followups: WARNUNG — Kadenz-Tage und Kontaktarten sind "
            "unterschiedlich lang; überzählige Einträge entfallen"
        )
    pairs = []
    # paired by POSITION and skipped pairwise: parsing the days first and
    # zipping afterwards would shift every later kind by one on a single
    # bad entry — an internal day could become a customer mail
    for raw, kind in zip(raw_days, kinds, strict=False):
        try:
            pairs.append((int(raw), kind))
        except ValueError:
            logger.warning("followups: Kadenz-Eintrag %r/%r ignoriert", raw, kind)
    plan, customer_touches = [], 0
    for day, kind in sorted(pairs, key=lambda pair: pair[0]):
        if kind not in FOLLOWUP_KINDS:
            logger.warning("followups: unbekannte Kontaktart %r ignoriert", kind)
            continue
        if kind == CUSTOMER:
            customer_touches += 1
            if customer_touches > customer_touch_count():
                continue
        plan.append((day, kind))
    return plan


# Under the default cadence, the first customer touch is D5.
# is D5. Only used when the configured cadence has NO customer touch at
# all — the KPI then says so instead of inventing a window.
FIRST_CUSTOMER_TOUCH_FALLBACK = 5


def first_customer_touch() -> tuple[int, str]:
    """(day, source) of the first CUSTOMER touch after the quote send:
    'Einstellung' (explicit KPI override), 'Kadenz' (derived from
    FOLLOWUP_CADENCE_DAYS/KINDS — the same plan the scheduler uses) or
    'Standard' (the cadence has no customer touch)."""
    override = settings.kpi_followup_first_customer_touch_day
    if override is not None:
        return override, "Einstellung"
    day = next((d for d, kind in cadence_plan() if kind == CUSTOMER), None)
    if day is None:
        return FIRST_CUSTOMER_TOUCH_FALLBACK, "Standard"
    return day, "Kadenz"


def schedule_followups(session, quote: Quote) -> list[FollowUp]:
    """Called when a quote is sent: one row per cadence touch, plus the
    delayed jobs that will act on each touch when its day comes."""
    now = datetime.now(timezone.utc)
    touches = [
        FollowUp(quote_id=quote.id, touch_no=touch_no, kind=kind,
                 due_at=now + timedelta(days=days), status="scheduled")
        for touch_no, (days, kind) in enumerate(cadence_plan(), start=1)
    ]
    session.add_all(touches)
    session.flush()
    return touches


def _quote_facts(session, followup: FollowUp, lang: str = "de") -> dict:
    """The facts a template names; notation follows `lang` (the
    customer's for a customer touch, German for the internal ones)."""
    quote = session.get(Quote, followup.quote_id)
    # rendered in Vienna like every other customer-facing date: a quote
    # sent at 00:30 local is 22:30 UTC the PREVIOUS day, so the nudge
    # named a date the customer never saw on their quote
    sent = (quote.sent_at or quote.created_at).astimezone(VIENNA)
    return {
        "datum": fmt_date(sent.date(), lang),
        # the notation of the quote mail and PDF it refers to
        "summe": (fmt_money(quote.total_net, lang)
                  if quote.total_net is not None else "—"),
        "version": quote.version,
        # the touch's planned day, not the wall clock: a job that runs
        # late (queue backlog, operator re-run) still names D3/D20
        "tage": max(0, (followup.due_at.astimezone(VIENNA).date()
                        - sent.date()).days),
    }


def customer_ordinal(session, followup: FollowUp) -> int:
    """1 for the chain's first customer touch, 2 for the second, ..."""
    rows = session.execute(select(FollowUp.touch_no, FollowUp.kind).where(
        FollowUp.quote_id == followup.quote_id)).all()
    return sum(1 for touch_no, kind in rows
               if kind not in INTERNAL_KINDS
               and touch_no <= followup.touch_no)


def render_draft(session, followup: FollowUp) -> str | None:
    """A customer touch's text in the customer's language, or None when
    no template exists for its place in the chain (e.g. a touch
    scheduled under an older, longer cadence) — the caller cancels it
    rather than improvise."""
    lang = customer_language(quote_inquiry(session, followup))
    template = CUSTOMER_TEMPLATES[lang].get(
        customer_ordinal(session, followup))
    if template is None:
        return None
    facts = _quote_facts(session, followup, lang)
    return template.format(datum=facts["datum"], summe=facts["summe"])


def render_internal(session, followup: FollowUp,
                    inquiry: Inquiry) -> tuple[str, str]:
    facts = _quote_facts(session, followup)
    customer = inquiry.customer.name if inquiry.customer else None
    kunde = (f"{customer} ({inquiry.sender_email})" if customer
             else inquiry.sender_email or "unbekannter Absender")
    link = f"{settings.base_url.rstrip('/')}/inquiries/{inquiry.id}"
    subject = INTERNAL_SUBJECTS[followup.kind].format(kunde=kunde)
    body = INTERNAL_TEXTS[followup.kind].format(kunde=kunde, link=link,
                                                **facts)
    return subject[:998], body


def approving_reviewer(session, inquiry: Inquiry) -> str | None:
    """The human who clicked the last quote approval — the salesperson
    the D3 reminder is for."""
    for actor in session.execute(
            select(InquiryEvent.actor).where(
                InquiryEvent.inquiry_id == inquiry.id,
                InquiryEvent.to_state == "approved")
            .order_by(InquiryEvent.created_at.desc())).scalars():
        if not actor.lower().startswith(WORKER_ACTOR_PREFIX):
            return actor
    return None


def internal_recipient(session, followup: FollowUp,
                       inquiry: Inquiry) -> tuple[str | None, str]:
    """(staff address, "") or (None, why the item stays in-app only).
    Only configured staff addresses qualify — the mailer re-checks."""
    if followup.kind == REMINDER:
        who = approving_reviewer(session, inquiry)
        if not who:
            return None, "nur in der App — kein freigebender Prüfer bekannt"
        if who.strip().lower() not in settings.reviewer_allowlist:
            return None, "nur in der App — Prüfer nicht mehr berechtigt"
    else:
        who = settings.escalation_email.strip()
        if not who:
            return None, ("nur in der App — keine Eskalationsadresse "
                          "konfiguriert")
    if inquiry.sender_email and \
            who.lower() == inquiry.sender_email.strip().lower():
        return None, "nur in der App — Empfänger wäre der Kunde"
    return who, ""


# follow_up.outcome is shown as-is in the German review UI ("entfallen
# (…)"), so every writer stores a German reason — never a machine code.
REASON_REPLY = "Kunde hat geantwortet"
_STATUS_REASON = {
    "won": "Auftrag gewonnen",
    "lost": "Auftrag verloren",
    "rejected": "Anfrage verworfen",
}
_STATUS_DE = {
    "received": "Eingegangen", "parsing": "Wird gelesen",
    "extracting": "Wird erfasst", "gap_check": "Prüfung Angaben",
    "awaiting_clarification": "Wartet auf Kunde", "matching": "Zuordnung",
    "pricing": "Kalkulation", "in_review": "Zur Prüfung",
    "approved": "Freigegeben", "sent": "Versendet",
}


def status_reason(status: str) -> str:
    """Why a touch died because its inquiry left 'sent' (German)."""
    if status in _STATUS_REASON:
        return _STATUS_REASON[status]
    return f"Anfrage nicht mehr versendet ({_STATUS_DE.get(status, status)})"


def outcome_label(outcome: str | None) -> str | None:
    """Display form of a stored outcome. Rows written before the reasons
    became German carry the old machine codes ('reply_received', 'won',
    'inquiry lost', 'approved by x'); they are translated here, every
    other text passes through unchanged."""
    if outcome is None:
        return None
    if outcome == "reply_received":
        return REASON_REPLY
    if outcome in ("won", "lost"):
        return status_reason(outcome)
    if outcome.startswith("inquiry "):
        return status_reason(outcome.removeprefix("inquiry "))
    if outcome.startswith("approved by "):
        return f"freigegeben: {outcome.removeprefix('approved by ')}"
    return outcome


def cancel_pending(session, inquiry: Inquiry, reason: str) -> int:
    """Kill every not-yet-sent touch for this inquiry's quotes, internal
    items included (a reminder about a quote the customer just answered
    is noise). Idempotent; the reason (German, shown in the UI) lands in
    the row's outcome."""
    quote_ids = [q.id for q in session.execute(
        select(Quote).where(Quote.inquiry_id == inquiry.id)).scalars()]
    if not quote_ids:
        return 0
    cancelled = 0
    candidates = set(PENDING[CUSTOMER]) | set(PENDING["internal"])
    for followup in session.execute(
            select(FollowUp).where(FollowUp.quote_id.in_(quote_ids),
                                   FollowUp.status.in_(candidates))
    ).scalars():
        if followup.status not in pending_statuses(followup.kind):
            continue
        move(followup, "cancelled")
        followup.outcome = reason
        cancelled += 1
    return cancelled


def quote_inquiry(session, followup: FollowUp) -> Inquiry:
    quote = session.get(Quote, followup.quote_id)
    return session.get(Inquiry, quote.inquiry_id)


# ------------------------------------------------------------- worklist

def _touch_item(followup: FollowUp, now: datetime) -> dict | None:
    """The open in-app item a touch represents right now, or None."""
    overdue = (followup.status == "scheduled"
               and followup.due_at <= now - OVERDUE_SLACK)
    note = None
    if is_internal(followup):
        if followup.status == "due":
            note = (f"Mail an {followup.recipient}"
                    if followup.sent_at and followup.recipient
                    else followup.outcome or "nur in der App")
        elif followup.status == "sending":
            note = ("Zustellung der internen Mail unklar — bitte Postfach "
                    "prüfen, dann als erledigt markieren")
        elif overdue:
            note = "überfällig — nicht ausgeführt (Warteschlange prüfen)"
    else:
        if followup.status == "drafted":
            note = "Entwurf wartet auf Freigabe"
        elif followup.status == "sending":
            note = ("Zustellung unklar — bitte Postfach prüfen, die Mail "
                    "wird nicht erneut gesendet")
        elif overdue:
            note = ("überfällig — Entwurf nicht erstellt (Warteschlange "
                    "prüfen)")
    if note is None:
        return None
    return {"followup_id": str(followup.id), "kind": followup.kind,
            "touch_no": followup.touch_no,
            "due_at": followup.due_at.isoformat(),
            "status": followup.status, "note": note}


def worklist(session, now: datetime | None = None,
             inquiry_ids: Iterable | None = None) -> dict:
    """What needs a human on SENT quotes, computed from stored rows only:
    due follow-up items (internal reminders, drafts awaiting approval,
    touches that never ran), escalations, and dead quotes — chain
    exhausted and no outcome after outcome_grace_days ('Ergebnis fehlt',
    'keine_antwort' suggested unless the customer wrote after the quote;
    the human confirms either way).

    When inquiry_ids is given, only those sent inquiries are loaded —
    used by the paginated inbox so a page of 50 rows never scans the
    whole database."""
    now = now or datetime.now(timezone.utc)
    out = {"followups_due": [], "escalations": [], "outcome_missing": [],
           "grace_days": settings.outcome_grace_days}
    inquiry_query = select(Inquiry).where(Inquiry.status == "sent")
    if inquiry_ids is not None:
        scoped_ids = list(inquiry_ids)
        if not scoped_ids:
            return out
        inquiry_query = inquiry_query.where(Inquiry.id.in_(scoped_ids))
    inquiries = {i.id: i for i in session.execute(inquiry_query).scalars()}
    if not inquiries:
        return out
    quotes, quote_owner = {}, {}
    for quote in session.execute(
            select(Quote).where(Quote.inquiry_id.in_(inquiries))
            .order_by(Quote.version)).scalars():
        quotes[quote.inquiry_id] = quote          # latest version wins
        quote_owner[quote.id] = quote.inquiry_id
    chains: dict = {}
    if quote_owner:
        for followup in session.execute(
                select(FollowUp).where(FollowUp.quote_id.in_(quote_owner))
                .order_by(FollowUp.due_at, FollowUp.touch_no)).scalars():
            chains.setdefault(quote_owner[followup.quote_id], []).append(
                followup)
    subjects = {
        inquiry_id: subject
        for inquiry_id, subject in session.execute(
            select(InboundMessage.inquiry_id, InboundMessage.subject)
            .where(InboundMessage.inquiry_id.in_(inquiries))
            .order_by(InboundMessage.received_at.desc(),
                      InboundMessage.id.desc())).all()
    }
    last_message = dict(session.execute(
        select(InboundMessage.inquiry_id,
               func.max(InboundMessage.received_at))
        .where(InboundMessage.inquiry_id.in_(inquiries))
        .group_by(InboundMessage.inquiry_id)).all())

    for inquiry_id, inquiry in inquiries.items():
        quote = quotes.get(inquiry_id)
        base = {"inquiry_id": str(inquiry_id),
                "sender_email": inquiry.sender_email,
                "subject": subjects.get(inquiry_id),
                "quote_version": quote.version if quote else None,
                "quote_total": (float(quote.total_net)
                                if quote and quote.total_net is not None
                                else None),
                "sent_at": (quote.sent_at.isoformat()
                            if quote and quote.sent_at else None)}
        chain = chains.get(inquiry_id, [])
        for followup in chain:
            item = _touch_item(followup, now)
            if item is None:
                continue
            bucket = ("escalations" if followup.kind == ESCALATION
                      else "followups_due")
            out[bucket].append({**base, **item})

        if quote is None or quote.sent_at is None:
            continue
        if any(f.status in LIVE for f in chain):
            continue
        anchor = max([quote.sent_at] + [f.due_at for f in chain])
        if now < anchor + timedelta(days=settings.outcome_grace_days):
            continue
        replied = (last_message.get(inquiry_id) is not None
                   and last_message[inquiry_id] > quote.sent_at)
        out["outcome_missing"].append({
            **base, "since": anchor.isoformat(),
            "customer_replied": replied,
            "suggested_reason": None if replied else "keine_antwort"})
    for bucket in ("followups_due", "escalations"):
        out[bucket].sort(key=lambda item: item["due_at"])
    out["outcome_missing"].sort(key=lambda item: item["since"])
    return out


def worklist_badges(listing: dict) -> dict:
    """inquiry_id -> the worklist flags, for the inbox rows."""
    badges: dict = {}
    for bucket, flag in (("followups_due", "followup_due"),
                         ("escalations", "escalation"),
                         ("outcome_missing", "outcome_missing")):
        for item in listing[bucket]:
            badges.setdefault(item["inquiry_id"], {})[flag] = True
    return badges

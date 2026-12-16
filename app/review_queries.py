"""Read-model assembly for the review screen (`review_bundle` and helpers).

Separated from `app/review.py` (write mutations and approval gates) so
view assembly and domain transitions stay easy to read independently.
"""

import ast
import itertools
import uuid

from sqlalchemy import select

from app.clarifications import SUPERSEDED, stale_reason
from app.config import settings
from app.followups import outcome_label
from app.gap_check import (
    SPECIAL_FIELD_LABELS,
    check_positions,
    field_label,
    load_matrix,
)
from app.kpi import is_confirmation
from app.models import (
    CatalogProduct,
    Clarification,
    Correction,
    FollowUp,
    InboundMessage,
    Inquiry,
    InquiryEvent,
    MatchCandidate,
    Position,
    Quote,
    QuoteLine,
    ReviewerNote,
)
from app.normalization import format_spec, format_temperatur
from app.quoting import (
    best_candidate_from_rows,
    current_quote,
    excluded_count_from_rows,
    fmt_qty,
    pricing_blocker,
)
from app.state_machine import S

# Once a human approved the quote, "not yet considered, check before the
# release" no longer describes a late message (see review_bundle).
APPROVAL_GIVEN = frozenset({S.APPROVED.value, S.SENT.value, S.WON.value,
                            S.LOST.value})

# Askable beyond the requirement matrix; gap_check never asks for these
# on its own, a reviewer may.
FIELD_ORDER = ("dn", "pn", "werkstoff", "anschluss", "medium",
               "liefertermin")

PARKED_LABELS = {
    "rounds_exhausted": "Rückfragen-Limit erreicht — das System fragt "
                        "nicht weiter nach",
    "no_positions": "Keine Positionen erkannt — die Anfrage wurde nicht "
                    "verstanden",
    "reviewer_request": "Rückfrage vom Prüfer angefordert",
    "phone_clarification": "Kein Mail-Absender — Rückfrage telefonisch "
                           "klären",
}


class ReviewError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def approval_ahead(status: str) -> bool:
    return status not in APPROVAL_GIVEN


def uncertain_below() -> float:
    """Extraction confidence threshold read at call time so config wins."""
    return settings.confidence_threshold


def inquiry_notes(session, inquiry_id) -> dict:
    """note id (str) -> ReviewerNote, for resolving events' note_id."""
    return {str(n.id): n for n in session.execute(
        select(ReviewerNote).where(ReviewerNote.inquiry_id == inquiry_id)
    ).scalars()}


def event_note(detail, notes: dict) -> str | None:
    """The note an event refers to: a reviewer note by note_id (None
    once scrubbed), else a SYSTEM note stored inline (gap_check's phone
    hint). Reviewer text is never stored inline since migration
    5d2a8c7e1f93; older events keep theirs (never updated)."""
    detail = detail or {}
    if "note_id" in detail:
        note = notes.get(str(detail["note_id"]))
        return note.text if note is not None else None
    return detail.get("note")


def inquiry_messages(session, inquiry_id) -> list[InboundMessage]:
    # (received_at, id): a stable order, so an attachment index names the
    # same file in the bundle and in the download route
    return list(session.execute(
        select(InboundMessage).where(InboundMessage.inquiry_id == inquiry_id)
        .order_by(InboundMessage.received_at, InboundMessage.id)
    ).scalars().all())


def display_value(field: str, value) -> str | None:
    if value is None:
        return None
    if field == "liefertermin" and isinstance(value, (list, tuple)) \
            and len(value) == 2:
        return value[0] if value[0] == value[1] else f"{value[0]} – {value[1]}"
    if field == "temperatur" and isinstance(value, (list, tuple)) \
            and len(value) == 2:
        return format_temperatur(value)
    if isinstance(value, (list, tuple, set)):
        return " / ".join(str(v) for v in value)
    return str(value)


def logged_display(entity: str, field: str, stored: str | None
                   ) -> str | None:
    """A correction-log value in its German display form."""
    if entity != "position" or stored is None or not stored.startswith("["):
        return stored
    try:
        parsed = ast.literal_eval(stored)
    except (ValueError, SyntaxError):
        return stored
    if not isinstance(parsed, (list, tuple)):
        return stored
    return display_value(field, parsed)


def _position_value(position: Position, field: str):
    if field == "quantity":
        return (f"{fmt_qty(position.quantity)} {position.unit or ''}".strip()
                if position.quantity is not None else None)
    if field == "product_family":
        return position.product_family
    return (position.specs or {}).get(field)


def identified_lines(events) -> dict:
    """{line_no: article_no} the gap stage recorded on its latest run
    (identified_by_article) — stored evidence, no catalog load."""
    for e in reversed(events):
        if e.actor == "worker:gap_check":
            return {x["line_no"]: x["article_no"]
                    for x in (e.detail or {}).get("identified_by_article")
                    or []}
    return {}


def current_gaps(positions, matrix: dict,
                 identified: dict | None = None) -> dict:
    """The structured gap list from STORED data — the same deterministic
    engine gap_check runs, plus low-confidence fields."""
    identified = identified or {}
    report = check_positions(
        [{"line_no": p.line_no, "product_family": p.product_family,
          "specs": p.specs, "quantity": p.quantity,
          "identified_by": identified.get(p.line_no)}
         for p in positions], matrix)
    family = {p.line_no: p.product_family for p in positions}
    missing = [{"line_no": g["line_no"], "field": g["field"],
                "label": field_label(matrix, family[g["line_no"]],
                                     g["field"])}
               for g in report.missing]
    reported = {(m["line_no"], m["field"]) for m in missing}
    missing += [{"line_no": p.line_no, "field": "quantity",
                 "label": SPECIAL_FIELD_LABELS["quantity"]}
                for p in positions if p.quantity is None
                and (p.line_no, "quantity") not in reported]
    verify = [{"line_no": v["line_no"], "field": v["field"],
               "label": field_label(matrix, family[v["line_no"]],
                                    v["field"]),
               "value": display_value(v["field"], v["value"])}
              for v in report.verify]
    uncertain = []
    threshold = uncertain_below()
    for p in positions:
        flagged = dict(p.uncertain or {})
        for field, confidence in (p.confidence or {}).items():
            if confidence is not None and confidence < threshold:
                flagged.setdefault(field, confidence)
        for field, confidence in sorted(flagged.items()):
            value = (p.specs or {}).get(field)
            if value is None:
                continue
            uncertain.append({
                "line_no": p.line_no, "field": field,
                "label": field_label(matrix, p.product_family, field),
                "value": display_value(field, value),
                "confidence": confidence})
    return {"missing": missing, "verify": verify,
            "unknown_family": report.unknown_family,
            "uncertain": uncertain}


def askable_fields(positions, matrix: dict, gaps: dict | None = None
                   ) -> list[dict]:
    """Every (position, field) a reviewer may ask about, with the current
    value and whether the dialog should preselect it."""
    gaps = gaps or current_gaps(positions, matrix)
    flagged: dict[tuple[int, str], str] = {}
    for key, why in (("missing", "fehlt"), ("verify", "prüfen"),
                     ("uncertain", "unsicher")):
        for item in gaps[key]:
            flagged.setdefault((item["line_no"], item["field"]), why)
    for line_no in gaps["unknown_family"]:
        flagged.setdefault((line_no, "product_family"), "fehlt")
    out = []
    for p in positions:
        spec_fields = (list((matrix.get(p.product_family) or {}).keys())
                       if p.product_family in matrix
                       else list((p.specs or {}).keys()))
        ordered = sorted(set(spec_fields) - set(SPECIAL_FIELD_LABELS),
                         key=lambda f: (FIELD_ORDER.index(f)
                                        if f in FIELD_ORDER else 99, f))
        for field in ["product_family", "quantity"] + ordered:
            reason = flagged.get((p.line_no, field))
            out.append({
                "line_no": p.line_no, "field": field,
                "label": field_label(matrix, p.product_family, field),
                "value": display_value(field, _position_value(p, field)),
                "preselect": reason is not None, "reason": reason})
    return out


def _message_activity_counts(inquiry, messages, quote, events
                             ) -> tuple[int, int]:
    """(stale_messages, unclassified_replies): pre-approval messages
    arriving after the last extraction, vs. post-send replies not yet
    classified."""
    extraction_times = [
        e.created_at for e in events
        if e.actor == "worker:extraction" and e.created_at is not None
    ]
    last_extraction = max(extraction_times) if extraction_times else None
    stale_messages = 0
    if last_extraction is not None and approval_ahead(inquiry.status):
        stale_messages = sum(
            1 for m in messages
            if m.received_at and m.received_at > last_extraction
        )
    unclassified_replies = 0
    if (inquiry.status == S.SENT.value and quote is not None
            and quote.sent_at is not None):
        classified = {
            ((e.detail or {}).get("reply_classification") or {})
            .get("inbound_message_id")
            for e in events
        }
        unclassified_replies = sum(
            1 for m in messages
            if m.received_at and m.received_at > quote.sent_at
            and str(m.id) not in classified
        )
    return stale_messages, unclassified_replies


def _build_messages_view(messages) -> list[dict]:
    attachment_index = itertools.count()
    return [
        {
            "subject": m.subject,
            "body": m.body_text,
            "received_at": m.received_at.isoformat() if m.received_at else None,
            "attachments": [
                {
                    "index": next(attachment_index),
                    "name": a.get("name"),
                    "status": a.get("parse_status"),
                    "parser": a.get("parser"),
                    "mime": a.get("mime"),
                    "size": a.get("size"),
                    "available": (
                        bool(a.get("uri"))
                        and not a.get("skipped")
                        and m.redacted_at is None
                    ),
                }
                for a in (m.attachments or [])
            ],
        }
        for m in messages
    ]


def _build_clarifications_view(session, inquiry, clarifications, positions,
                               events, matrix, notes) -> list[dict]:
    reviewer_rounds = {
        (e.detail or {}).get("clarification_id"): e
        for e in events
        if (e.detail or {}).get("reviewer_request")
    }
    out = []
    for c in clarifications:
        request = reviewer_rounds.get(str(c.id))
        out.append({
            "id": str(c.id),
            "round": c.round_no,
            "status": c.status,
            "missing_fields": [
                {
                    **entry,
                    "kind": entry.get("kind") or "missing",
                    "label": (
                        "Frage" if entry.get("kind") == "question"
                        else field_label(
                            matrix,
                            next(
                                (p.product_family for p in positions
                                 if p.line_no == entry.get("line_no")),
                                None,
                            ),
                            entry.get("field", ""),
                        )
                    ),
                }
                for entry in (c.missing_fields or [])
            ],
            "draft": c.draft_email,
            "requested_by": request.actor if request else None,
            "note": event_note(request.detail, notes) if request else None,
            "drafting": c.status == "draft" and not c.draft_email,
            "stale": (
                c.status == SUPERSEDED
                or (
                    c.status in ("draft", "approved")
                    and stale_reason(session, c, inquiry) is not None
                )
            ),
            "sent_at": c.sent_at.isoformat() if c.sent_at else None,
        })
    return out


def _build_positions_view(positions, candidate_rows, products,
                          lines) -> list[dict]:
    lines_by_position = {ln.position_id: ln for ln in lines}

    def _pricing_alerts(position) -> list:
        if position.id in lines_by_position:
            return []
        rows = candidate_rows.get(position.id, [])
        best = (
            best_candidate_from_rows(rows)
            if position.quantity is not None else None
        )
        blocker = pricing_blocker(
            position,
            best,
            products.get(best.product_id) if best else None,
            excluded_count_from_rows(rows)
            if best is None and position.quantity is not None else 0,
        )
        return [blocker] if blocker else []

    out = []
    for p in positions:
        ln = lines_by_position.get(p.id)
        out.append({
            "id": str(p.id),
            "line_no": p.line_no,
            "quantity": float(p.quantity) if p.quantity is not None else None,
            "unit": p.unit,
            "family": p.product_family,
            "free_text": p.free_text,
            "specs": p.specs,
            "spec_text": {
                k: format_spec(k, v) for k, v in (p.specs or {}).items()
            },
            "confidence": p.confidence,
            "uncertain": p.uncertain or {},
            "candidates": [
                {
                    "id": str(c.id),
                    "article_no": products[c.product_id].article_no,
                    "name": products[c.product_id].name,
                    "rank": c.rank,
                    "score": c.score,
                    "layer": c.layer,
                    "reasoning": c.reasoning,
                    "chosen": c.chosen,
                }
                for c in candidate_rows.get(p.id, [])
            ],
            "pricing_alerts": _pricing_alerts(p),
            "line": (
                {
                    "id": str(ln.id),
                    "unit_price": float(ln.unit_price),
                    "discount_pct": float(ln.discount_pct),
                    "line_total": float(ln.line_total),
                    "applied_rules": ln.applied_rules,
                }
                if ln is not None else None
            ),
        })
    return out


def revision_notes(events, positions, matrix) -> list[str]:
    """What the pass after a reviewer round could NOT merge silently
    (app.workers.extraction._revise_positions, pricing's carried
    overrides) — German, from the latest extraction and pricing events
    of that pass. Empty unless the latest extraction was a revision."""
    extraction = next(
        (e for e in reversed(events) if e.actor == "worker:extraction"), None
    )
    if extraction is None:
        return []
    detail = extraction.detail or {}
    if not detail.get("revision"):
        return []
    family = {p.line_no: p.product_family for p in positions}
    notes = [
        f"Position {line_no} ist in der neuen Erfassung nicht "
        "mehr enthalten — sie steht unverändert im Angebot; bitte prüfen"
        for line_no in detail.get("vanished_positions", [])
    ]
    for item in detail.get("replaced_reviewer_values", []):
        label = field_label(matrix, family.get(item["line_no"]), item["field"])
        notes.append(
            f"Position {item['line_no']}: {label} — die Kundenantwort "
            f"({item.get('reading')}) weicht von Ihrer Korrektur "
            f"({item.get('reviewer')}) ab; übernommen und als unsicher markiert"
        )
    for item in detail.get("kept_reviewer_values", []):
        label = field_label(matrix, family.get(item["line_no"]), item["field"])
        notes.append(
            f"Position {item['line_no']}: {label} — Ihre Korrektur bleibt bestehen"
        )
    pricing = next(
        (
            e for e in reversed(events)
            if e.actor == "worker:pricing"
            and e.created_at >= extraction.created_at
        ),
        None,
    )
    notes.extend(
        f"Position {line_no}: Ihr manueller Preis entfällt — der Position "
        "ist jetzt ein anderer Artikel zugeordnet"
        for line_no in (
            (pricing.detail or {}).get("overrides_dropped", [])
            if pricing
            else []
        )
    )
    return notes


def parked_reason(inquiry, events, positions, matrix,
                  notes: dict | None = None) -> dict | None:
    """Why an inquiry sits in awaiting_clarification, from the event that
    put it there."""
    if inquiry.status != S.AWAITING_CLARIFICATION.value:
        return None
    event = next(
        (e for e in reversed(events)
         if e.to_state == S.AWAITING_CLARIFICATION.value),
        None,
    )
    if event is None:
        return None
    detail = event.detail or {}
    for reason in ("rounds_exhausted", "no_positions", "reviewer_request",
                   "phone_clarification"):
        if detail.get(reason):
            break
    else:
        return None
    family = {p.line_no: p.product_family for p in positions}
    open_gaps = [
        {
            "line_no": g.get("line_no"),
            "field": g.get("field"),
            "label": field_label(
                matrix, family.get(g.get("line_no")), g.get("field", "")
            ),
            "value": display_value(g.get("field", ""), g.get("value")),
        }
        for g in detail.get("open_gaps", [])
    ]
    label = PARKED_LABELS[reason]
    reference = (
        reason == "no_positions" and inquiry.references_inquiry_id is not None
    )
    if reference:
        label = (
            "Keine eigenen Positionen — die Anfrage verweist auf ein "
            "früheres Angebot"
        )
    return {
        "reason": reason,
        "label": label,
        "at": event.created_at.isoformat(),
        "actor": event.actor,
        "note": event_note(detail, notes or {}),
        "open_gaps": open_gaps,
        "reference": reference,
    }


def _load_review_data(session, inquiry: Inquiry) -> dict:
    """Load every DB collection needed to render `review_bundle` in a
    fixed small set of bulk queries (zero per-position N+1)."""
    messages = inquiry_messages(session, inquiry.id)
    positions = session.execute(
        select(Position).where(Position.inquiry_id == inquiry.id)
        .order_by(Position.line_no)
    ).scalars().all()
    quote = current_quote(session, inquiry.id)
    lines = (
        session.execute(
            select(QuoteLine).where(QuoteLine.quote_id == quote.id)
        ).scalars().all()
        if quote else []
    )
    position_ids = [p.id for p in positions]
    candidate_rows: dict = {}
    if position_ids:
        for c in session.execute(
            select(MatchCandidate)
            .where(MatchCandidate.position_id.in_(position_ids))
            .order_by(MatchCandidate.rank)
        ).scalars():
            candidate_rows.setdefault(c.position_id, []).append(c)
    product_ids = {
        c.product_id for rows in candidate_rows.values() for c in rows
    }
    products = (
        {
            p.id: p
            for p in session.execute(
                select(CatalogProduct).where(CatalogProduct.id.in_(product_ids))
            ).scalars()
        }
        if product_ids else {}
    )
    clarifications = session.execute(
        select(Clarification).where(Clarification.inquiry_id == inquiry.id)
        .order_by(Clarification.round_no)
    ).scalars().all()
    events = session.execute(
        select(InquiryEvent).where(InquiryEvent.inquiry_id == inquiry.id)
        .order_by(InquiryEvent.created_at)
    ).scalars().all()
    corrections = session.execute(
        select(Correction).where(Correction.inquiry_id == inquiry.id)
        .order_by(Correction.created_at)
    ).scalars().all()
    quote_ids = [
        q_id
        for q_id in session.execute(
            select(Quote.id).where(Quote.inquiry_id == inquiry.id)
        ).scalars()
    ]
    followups = (
        session.execute(
            select(FollowUp).where(FollowUp.quote_id.in_(quote_ids))
            .order_by(FollowUp.touch_no)
        ).scalars().all()
        if quote_ids else []
    )
    return {
        "messages": messages,
        "positions": positions,
        "quote": quote,
        "lines": lines,
        "candidate_rows": candidate_rows,
        "products": products,
        "clarifications": clarifications,
        "events": events,
        "corrections": corrections,
        "followups": followups,
        "matrix": load_matrix(session),
        "notes": inquiry_notes(session, inquiry.id),
    }


def review_bundle(session, inquiry_id) -> dict:
    inquiry = session.get(Inquiry, uuid.UUID(str(inquiry_id)))
    if inquiry is None:
        raise ReviewError(404, "Vorgang nicht gefunden")
    data = _load_review_data(session, inquiry)
    messages = data["messages"]
    positions = data["positions"]
    quote = data["quote"]
    lines = data["lines"]
    candidate_rows = data["candidate_rows"]
    products = data["products"]
    clarifications = data["clarifications"]
    events = data["events"]
    corrections = data["corrections"]
    followups = data["followups"]
    matrix = data["matrix"]
    notes = data["notes"]

    stale_messages, unclassified_replies = _message_activity_counts(
        inquiry, messages, quote, events
    )
    gaps = current_gaps(positions, matrix, identified_lines(events))

    return {
        "inquiry": {
            "id": str(inquiry.id),
            "status": inquiry.status,
            "sender_email": inquiry.sender_email,
            "product_family": inquiry.product_family,
            "created_at": inquiry.created_at.isoformat(),
            "delivery_address": inquiry.delivery_address,
        },
        "messages": _build_messages_view(messages),
        "positions": _build_positions_view(
            positions, candidate_rows, products, lines
        ),
        "quote": (
            {
                "id": str(quote.id),
                "version": quote.version,
                "status": quote.status,
                "total_net": (
                    float(quote.total_net)
                    if quote.total_net is not None else None
                ),
                "sent_at": (
                    quote.sent_at.isoformat() if quote.sent_at else None
                ),
                "loss_reason": quote.loss_reason,
            }
            if quote else None
        ),
        "clarifications": _build_clarifications_view(
            session, inquiry, clarifications, positions, events, matrix, notes
        ),
        "events": [
            {
                "from": e.from_state,
                "to": e.to_state,
                "actor": e.actor,
                "at": e.created_at.isoformat(),
                "detail": e.detail,
            }
            for e in events
        ],
        "corrections": [
            {
                "entity": c.entity,
                "field": c.field,
                "old": logged_display(c.entity, c.field, c.old_value),
                "new": logged_display(c.entity, c.field, c.new_value),
                "confirmed": is_confirmation(c),
                "actor": c.actor,
                "at": c.created_at.isoformat(),
            }
            for c in corrections
        ],
        "followups": [
            {
                "id": str(f.id),
                "touch_no": f.touch_no,
                "kind": f.kind,
                "recipient": f.recipient,
                "due_at": f.due_at.isoformat(),
                "status": f.status,
                "draft": f.draft_email,
                "outcome": outcome_label(f.outcome),
                "sent_at": f.sent_at.isoformat() if f.sent_at else None,
            }
            for f in followups
        ],
        "stale_messages": stale_messages,
        "unclassified_replies": unclassified_replies,
        "revision_notes": revision_notes(events, positions, matrix),
        "gaps": gaps,
        "parked": parked_reason(inquiry, events, positions, matrix, notes),
        "clarification_options": {
            "rounds_used": sum(
                1 for c in clarifications if c.status != SUPERSEDED
            ),
            "rounds_max": settings.clarification_max_rounds,
            "fields": askable_fields(positions, matrix, gaps),
        },
    }

"""Paginated inbox read-model queries (`list_inbox_inquiries`).

Separated from `app/routes/inquiries.py` so the HTTP layer stays thin while
badge and summary aggregation stays independently testable.
"""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import followups, intake
from app.models import InboundMessage, Inquiry, InquiryEvent, Quote
from app.review_queries import approval_ahead


def list_inbox_inquiries(
    session: Session, *, limit: int = 50, offset: int = 0
) -> list[dict[str, Any]]:
    """Return one page of inquiries with pre-aggregated inbox badges.

    Short-circuits immediately after the single page query when the page
    is empty so auxiliary badge queries never run unnecessarily.
    """
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    rows = session.execute(
        select(Inquiry)
        .order_by(Inquiry.created_at.desc(), Inquiry.id.desc())
        .offset(offset)
        .limit(limit)
    ).scalars().all()
    if not rows:
        return []

    ids = [i.id for i in rows]
    quotes = {
        q.inquiry_id: q
        for q in session.execute(
            select(Quote)
            .where(Quote.inquiry_id.in_(ids))
            .order_by(Quote.version)
        ).scalars()
    }
    genesis_details = {
        iid: detail
        for iid, detail in session.execute(
            select(InquiryEvent.inquiry_id, InquiryEvent.detail)
            .where(
                InquiryEvent.inquiry_id.in_(ids),
                InquiryEvent.from_state.is_(None),
            )
            .order_by(InquiryEvent.created_at, InquiryEvent.id)
        ).all()
    }
    review_details = {
        iid: detail
        for iid, detail in session.execute(
            select(InquiryEvent.inquiry_id, InquiryEvent.detail)
            .where(
                InquiryEvent.inquiry_id.in_(ids),
                InquiryEvent.to_state == "in_review",
            )
            .order_by(InquiryEvent.created_at, InquiryEvent.id)
        ).all()
    }
    extraction_at = {
        iid: ts
        for iid, ts in session.execute(
            select(InquiryEvent.inquiry_id, func.max(InquiryEvent.created_at))
            .where(
                InquiryEvent.inquiry_id.in_(ids),
                InquiryEvent.actor == "worker:extraction",
            )
            .group_by(InquiryEvent.inquiry_id)
        ).all()
    }
    last_message_at = {
        iid: ts
        for iid, ts in session.execute(
            select(
                InboundMessage.inquiry_id,
                func.max(InboundMessage.received_at),
            )
            .where(InboundMessage.inquiry_id.in_(ids))
            .group_by(InboundMessage.inquiry_id)
        ).all()
    }

    first_channel: dict[Any, Any] = {}
    first_subject: dict[Any, Any] = {}
    for iid, channel, subject in session.execute(
        select(
            InboundMessage.inquiry_id,
            InboundMessage.channel,
            InboundMessage.subject,
        )
        .where(InboundMessage.inquiry_id.in_(ids))
        .order_by(InboundMessage.received_at.desc(), InboundMessage.id.desc())
    ).all():
        first_channel[iid] = channel  # last write = earliest
        first_subject[iid] = subject

    awaiting_detail: dict[Any, dict[str, Any]] = {}
    for iid, detail in session.execute(
        select(InquiryEvent.inquiry_id, InquiryEvent.detail)
        .where(
            InquiryEvent.inquiry_id.in_(ids),
            InquiryEvent.to_state == "awaiting_clarification",
        )
        .order_by(InquiryEvent.created_at, InquiryEvent.id)
    ).all():
        awaiting_detail[iid] = detail or {}  # latest wait wins

    reference_flag = set(
        session.execute(
            select(InquiryEvent.inquiry_id).where(
                InquiryEvent.inquiry_id.in_(ids),
                InquiryEvent.detail["reference"]["status"].astext
                == "none_found",
            )
        ).scalars()
    )
    sent_ids = [i.id for i in rows if i.status == "sent"]
    followup_badges = (
        followups.worklist_badges(
            followups.worklist(session, inquiry_ids=sent_ids)
        )
        if sent_ids
        else {}
    )

    out: list[dict[str, Any]] = []
    for i in rows:
        genesis = genesis_details.get(i.id) or {}
        review = review_details.get(i.id) or {}
        quote = quotes.get(i.id)
        extracted = extraction_at.get(i.id)
        last_msg = last_message_at.get(i.id)
        intake_info = intake.intake_badges(i, genesis, first_channel.get(i.id))
        intake_info["reference"] = (
            "linked"
            if i.references_inquiry_id
            else "none_found" if i.id in reference_flag else None
        )
        intake_info["phone_clarification"] = bool(
            i.status == "awaiting_clarification"
            and awaiting_detail.get(i.id, {}).get("phone_clarification")
        )
        out.append({
            "id": str(i.id),
            "status": i.status,
            "sender_email": i.sender_email,
            "subject": first_subject.get(i.id),
            "product_family": i.product_family,
            "created_at": i.created_at.isoformat(),
            "badges": {
                "duplicate_suspect": bool(genesis.get("duplicate_suspects")),
                "alerts": len(review.get("alerts", [])),
                "unpriced": len(review.get("unpriced_positions", [])),
                "stale_messages": bool(
                    approval_ahead(i.status)
                    and extracted
                    and last_msg
                    and last_msg > extracted
                ),
                "reply_after_send": bool(
                    i.status == "sent"
                    and quote is not None
                    and quote.sent_at
                    and last_msg
                    and last_msg > quote.sent_at
                ),
                **{
                    flag: False
                    for flag in ("followup_due", "escalation", "outcome_missing")
                },
                **followup_badges.get(str(i.id), {}),
            },
            "quote_total": (
                float(quote.total_net)
                if quote and quote.total_net is not None
                else None
            ),
            "intake": intake_info,
        })
    return out

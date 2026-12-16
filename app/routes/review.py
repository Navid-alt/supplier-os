"""Review desk routes: bundle, audit events, spec/match/price overrides, approval, outcome, reject."""

import uuid

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import auth
from app.db import get_session
from app.models import InquiryEvent
from app.response_schemas import ReviewBundleResponse
from app.review import (
    approve_and_send,
    choose_match,
    edit_spec,
    override_line,
    reject,
    review_bundle,
    set_outcome,
)
from app.schemas import (
    ChooseMatchRequest,
    OutcomeRequest,
    QuoteLineOverrideRequest,
    RejectRequest,
    SpecEditRequest,
)

router = APIRouter(tags=["review"])


@router.get("/inquiries/{inquiry_id}/review", response_model=ReviewBundleResponse)
def get_review_bundle(inquiry_id: uuid.UUID,
                      session: Session = Depends(get_session),
                      reviewer: str = auth.ReviewerDep):
    return review_bundle(session, inquiry_id)


@router.get("/inquiries/{inquiry_id}/events")
def inquiry_events(inquiry_id: uuid.UUID,
                   session: Session = Depends(get_session),
                   reviewer: str = auth.ReviewerDep):
    rows = session.execute(
        select(InquiryEvent)
        .where(InquiryEvent.inquiry_id == inquiry_id)
        .order_by(InquiryEvent.created_at)
    ).scalars().all()
    if not rows:
        raise HTTPException(404, "no events for this inquiry")
    return [
        {
            "from": e.from_state,
            "to": e.to_state,
            "actor": e.actor,
            "at": e.created_at.isoformat(),
            "detail": e.detail,
        }
        for e in rows
    ]


@router.patch("/positions/{position_id}/specs")
def patch_spec(position_id: uuid.UUID, payload: SpecEditRequest,
               session: Session = Depends(get_session),
               reviewer: str = auth.ReviewerDep):
    quote = edit_spec(session, position_id, payload.field,
                      payload.value, reviewer)
    session.commit()
    return {"quote_version": quote.version}


@router.post("/positions/{position_id}/choose-match")
def post_choose_match(position_id: uuid.UUID, payload: ChooseMatchRequest,
                      session: Session = Depends(get_session),
                      reviewer: str = auth.ReviewerDep):
    quote = choose_match(session, position_id, payload.candidate_id, reviewer)
    session.commit()
    return {"quote_version": quote.version}


@router.patch("/quote-lines/{line_id}")
def patch_quote_line(line_id: uuid.UUID, payload: QuoteLineOverrideRequest,
                     session: Session = Depends(get_session),
                     reviewer: str = auth.ReviewerDep):
    quote = override_line(
        session, line_id, payload.field, payload.value, reviewer
    )
    session.commit()
    return {"quote_version": quote.version}


@router.post("/inquiries/{inquiry_id}/approve")
def post_approve(inquiry_id: uuid.UUID,
                 session: Session = Depends(get_session),
                 reviewer: str = auth.ReviewerDep):
    """THE human gate: in_review -> approved (human-only edge) -> quote
    mail out -> sent. The reviewer's login email is the recorded actor."""
    quote, outbound = approve_and_send(session, inquiry_id, reviewer)
    session.commit()
    return {
        "status": "sent",
        "quote_version": quote.version,
        "message_id": outbound.message_id_header,
    }


@router.post("/inquiries/{inquiry_id}/outcome")
def post_outcome(inquiry_id: uuid.UUID, payload: OutcomeRequest,
                 session: Session = Depends(get_session),
                 reviewer: str = auth.ReviewerDep):
    """{"outcome": "won"|"lost", "loss_reason": ..., "note": ...} — a
    loss REQUIRES a reason, 422 otherwise."""
    inquiry = set_outcome(
        session, inquiry_id, payload.outcome, reviewer,
        loss_reason=payload.loss_reason, note=payload.note,
    )
    session.commit()
    return {"status": inquiry.status}


@router.post("/inquiries/{inquiry_id}/reject")
def post_reject(inquiry_id: uuid.UUID,
                payload: RejectRequest = Body(default_factory=RejectRequest),
                session: Session = Depends(get_session),
                reviewer: str = auth.ReviewerDep):
    inquiry = reject(session, inquiry_id, reviewer, reason=payload.reason)
    session.commit()
    return {"status": inquiry.status}

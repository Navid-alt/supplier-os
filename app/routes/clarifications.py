"""Clarification round routes: reviewer request, listing, draft edits, and approval gate."""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import auth, intake
from app.clarifications import stale_reason, supersede
from app.db import get_session
from app.models import Clarification, Inquiry
from app.review import record_correction, request_clarification
from app.schemas import ClarificationRequestBody, DraftEditRequest
from app.state_machine import WORKER_ACTOR_PREFIX

router = APIRouter(tags=["clarifications"])


@router.post("/inquiries/{inquiry_id}/request-clarification")
def post_request_clarification(
    inquiry_id: uuid.UUID,
    payload: ClarificationRequestBody,
    session: Session = Depends(get_session),
    reviewer: str = auth.ReviewerDep,
):
    """Reviewer-initiated clarification: human edge in_review ->
    awaiting_clarification plus a DRAFT that takes the normal approve/send
    path — nothing is mailed by this call."""
    clarification = request_clarification(
        session, inquiry_id, reviewer,
        fields=payload.fields, questions=payload.questions, note=payload.note,
    )
    session.commit()
    result: dict = {
        "id": str(clarification.id),
        "round": clarification.round_no,
        "status": clarification.status,
        "drafting": clarification.draft_email is None,
    }
    if clarification.draft_email is None:
        from app.workers.queue import enqueue
        from app.workers.review_drafting import (
            draft_reviewer_clarification_job,
        )

        try:
            enqueue(
                "drafting", draft_reviewer_clarification_job,
                str(clarification.id),
            )
        except Exception:
            result["drafting"] = False
            result["warning"] = (
                "Warteschlange nicht erreichbar — bitte den Rückfrage-Text "
                "selbst verfassen"
            )
    return result


@router.get("/inquiries/{inquiry_id}/clarifications")
def inquiry_clarifications(inquiry_id: uuid.UUID,
                           session: Session = Depends(get_session),
                           reviewer: str = auth.ReviewerDep):
    rows = session.execute(
        select(Clarification).where(Clarification.inquiry_id == inquiry_id)
        .order_by(Clarification.round_no)
    ).scalars().all()
    return [
        {
            "id": str(c.id),
            "round": c.round_no,
            "status": c.status,
            "missing_fields": c.missing_fields,
            "draft": c.draft_email,
            "sent_at": c.sent_at.isoformat() if c.sent_at else None,
        }
        for c in rows
    ]


@router.patch("/clarifications/{clarification_id}")
def patch_clarification(clarification_id: uuid.UUID,
                        payload: DraftEditRequest,
                        session: Session = Depends(get_session),
                        reviewer: str = auth.ReviewerDep):
    """Edit the draft text before approving — corrected like everything."""
    clarification = session.get(Clarification, clarification_id)
    if clarification is None:
        raise HTTPException(404, "no such clarification")
    if clarification.status != "draft":
        raise HTTPException(409, "nur Entwürfe sind bearbeitbar")
    old = clarification.draft_email
    clarification.draft_email = payload.draft
    record_correction(
        session, clarification.inquiry_id, "clarification", clarification.id,
        "draft_email", old, payload.draft, reviewer, "gap_check",
    )
    session.commit()
    return {"status": "draft", "id": str(clarification.id)}


@router.post("/clarifications/{clarification_id}/approve")
def approve_clarification(clarification_id: uuid.UUID,
                          session: Session = Depends(get_session),
                          reviewer: str = auth.ReviewerDep):
    """Authenticated clarification approval gate."""
    assert not reviewer.lower().startswith(WORKER_ACTOR_PREFIX)
    clarification = session.get(
        Clarification, clarification_id, with_for_update=True
    )
    if clarification is None:
        raise HTTPException(404, "no such clarification")
    if clarification.status != "draft":
        raise HTTPException(
            409,
            f"status is {clarification.status!r}, only drafts can be approved",
        )
    if not (clarification.draft_email or "").strip():
        raise HTTPException(
            409, "Entwurf ist noch leer — warten oder Text selbst verfassen"
        )
    inquiry = session.get(Inquiry, clarification.inquiry_id)
    if inquiry is None:
        raise HTTPException(404, "Vorgang nicht gefunden")
    reason = intake.unmailable_reason(inquiry.sender_email)
    if reason:
        raise HTTPException(
            409,
            f"Rückfrage nicht per E-Mail versendbar ({reason}) — "
            "telefonisch klären oder Absender nachtragen",
        )
    stale = stale_reason(session, clarification, inquiry)
    if stale is not None:
        supersede(session, clarification)
        session.commit()
        raise HTTPException(409, f"Dieser Entwurf ist veraltet — {stale}")
    clarification.status = "approved"
    session.commit()

    from app.workers.drafting import send_clarification_job
    from app.workers.queue import enqueue

    try:
        enqueue("drafting", send_clarification_job, str(clarification.id))
    except Exception:
        clarification.status = "draft"
        session.commit()
        raise HTTPException(
            503,
            "Warteschlange nicht erreichbar -- Freigabe wurde "
            "zurueckgenommen, bitte erneut freigeben",
        ) from None
    return {
        "id": str(clarification.id),
        "status": "approved",
        "actor": reviewer,
        "send": "enqueued",
    }

"""Follow-up cadence routes."""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import auth, followups
from app.db import get_session
from app.models import FollowUp
from app.review import (
    acknowledge_followup,
    dismiss_followup,
    record_correction,
)
from app.schemas import DraftEditRequest

router = APIRouter(prefix="/followups", tags=["followups"])


@router.get("/worklist")
def followup_worklist(session: Session = Depends(get_session),
                      reviewer: str = auth.ReviewerDep):
    """Everything on sent quotes that needs a human: due follow-up items,
    escalations, and dead quotes ('Ergebnis fehlt')."""
    return followups.worklist(session)


@router.patch("/{followup_id}")
def patch_followup(followup_id: uuid.UUID, payload: DraftEditRequest,
                   session: Session = Depends(get_session),
                   reviewer: str = auth.ReviewerDep):
    """Edit a drafted touch before approving — the human gate is a full
    safety net (decline, edit, or send), not a yes/no valve. Corrected
    like every other human edit."""
    followup = session.get(FollowUp, followup_id)
    if followup is None:
        raise HTTPException(404, "no such follow-up")
    if followup.status != "drafted":
        raise HTTPException(
            409,
            f"status is {followup.status!r}, only drafted touches are editable",
        )
    inquiry = followups.quote_inquiry(session, followup)
    old = followup.draft_email
    followup.draft_email = payload.draft
    record_correction(
        session, inquiry.id, "followup", followup.id, "draft_email",
        old, payload.draft, reviewer, "followup",
    )
    session.commit()
    return {"id": str(followup.id), "status": "drafted"}


@router.post("/{followup_id}/approve")
def approve_followup(followup_id: uuid.UUID,
                     session: Session = Depends(get_session),
                     reviewer: str = auth.ReviewerDep):
    """Per-touch human approval: one click per follow-up, sent by the
    worker, never automatic."""
    followup = session.get(FollowUp, followup_id, with_for_update=True)
    if followup is None:
        raise HTTPException(404, "no such follow-up")
    if followups.is_internal(followup) or followup.status != "drafted":
        raise HTTPException(
            409,
            f"status is {followup.status!r}, only drafted customer touches "
            "can be approved",
        )
    followups.move(followup, "approved")
    followup.outcome = f"freigegeben: {reviewer}"
    session.commit()
    from app.workers.followup import send_followup_job
    from app.workers.queue import enqueue

    try:
        enqueue("followup", send_followup_job, str(followup.id))
    except Exception:
        # same recovery as clarification approval: never strand the row
        # in 'approved' with no job behind it
        followups.move(followup, "drafted")
        followup.outcome = None
        session.commit()
        raise HTTPException(
            503,
            "Warteschlange nicht erreichbar -- Freigabe wurde "
            "zurueckgenommen, bitte erneut freigeben",
        ) from None
    return {"id": str(followup.id), "status": "approved", "send": "enqueued"}


@router.post("/{followup_id}/done")
def followup_done(followup_id: uuid.UUID,
                  session: Session = Depends(get_session),
                  reviewer: str = auth.ReviewerDep):
    """'Erledigt' on an internal item (D3 reminder / D20 escalation)."""
    followup = acknowledge_followup(session, followup_id, reviewer)
    session.commit()
    return {"id": str(followup.id), "status": followup.status}


@router.post("/{followup_id}/dismiss")
def followup_dismiss(followup_id: uuid.UUID,
                     session: Session = Depends(get_session),
                     reviewer: str = auth.ReviewerDep):
    """Decline a drafted customer touch — it is not sent."""
    followup = dismiss_followup(session, followup_id, reviewer)
    session.commit()
    return {"id": str(followup.id), "status": followup.status}

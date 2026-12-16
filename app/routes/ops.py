"""Operations routes: queue health, staff replies, operating mode, mail-sink outbox."""

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import auth, mailsink
from app.config import settings
from app.db import get_session
from app.mailer import is_internal_message_id
from app.models import STAFF_REPLY_CHANNEL, InboundMessage

router = APIRouter(prefix="/ops", tags=["ops"])

_OUTBOX_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, no-store",
}


def _outbox_path(name: str):
    path = mailsink.mail_path(name)
    if path is None:
        raise HTTPException(404, "Mail nicht gefunden")
    return path


@router.get("/queues")
def queue_health(reviewer: str = auth.ReviewerDep):
    """Queue depths + failed-job counts. A permanently failing inquiry must
    be visible here, never silently parked. Reviewer-auth (S7b) — for an
    unauthenticated monitor probe, point Uptime Kuma at /health/ready."""
    from rq.registry import FailedJobRegistry

    from app.workers.queue import queues, redis_conn

    out = {}
    for name, q in queues.items():
        failed = FailedJobRegistry(name, connection=redis_conn)
        out[name] = {"pending": q.count, "failed": failed.count}
    return out


@router.get("/staff-replies")
def staff_replies(limit: int = 50, session: Session = Depends(get_session),
                  reviewer: str = auth.ReviewerDep):
    """Mail that answered one of OUR internal notifications (follow-up
    reminder/escalation, magic link), or such a notification itself
    delivered back into the intake mailbox (own_mail — a staff address
    feeds the inbox): recorded at intake WITHOUT an inquiry, never routed
    into a customer conversation. Listed here so a staff reply is seen,
    not silently parked (flag-never-drop)."""
    rows = session.execute(
        select(InboundMessage)
        .where(InboundMessage.channel == STAFF_REPLY_CHANNEL)
        .order_by(InboundMessage.received_at.desc())
        .limit(max(1, min(limit, 200)))
    ).scalars().all()
    return [
        {
            "id": str(m.id),
            "received_at": m.received_at.isoformat(),
            "sender_email": m.sender_email,
            "subject": m.subject,
            "in_reply_to": m.in_reply_to_header,
            "own_mail": is_internal_message_id(m.message_id_header),
            "redacted": m.redacted_at is not None,
        }
        for m in rows
    ]


@router.get("/mode")
def ops_mode(reviewer: str = auth.ReviewerDep):
    """Operating mode for the UI: the shadow-operation banner and whether
    mail goes to the sink ('Postausgang') instead of SMTP."""
    return {"shadow_mode": settings.shadow_mode, "mail_sink": mailsink.active()}


@router.get("/outbox")
def outbox(limit: int = 200, reviewer: str = auth.ReviewerDep):
    """The mail sink's 'Postausgang': every mail the box wrote instead of
    sending (newest first). Read-only. Login mails are never listed —
    the link inside is a live credential."""
    return {
        "active": mailsink.active(),
        "items": mailsink.list_mails(max(1, min(limit, 1000))),
    }


@router.get("/outbox/{name}")
def outbox_mail(name: str, reviewer: str = auth.ReviewerDep):
    """The sunk mail as the complete .eml (download)."""
    return FileResponse(
        _outbox_path(name),
        media_type="message/rfc822",
        filename=name,
        headers=_OUTBOX_HEADERS,
        content_disposition_type="attachment",
    )


@router.get("/outbox/{name}/view")
def outbox_view(name: str, reviewer: str = auth.ReviewerDep):
    """Headers, the text part and the attachment list of one sunk mail."""
    return mailsink.view(_outbox_path(name))


@router.get("/outbox/{name}/attachments/{index}")
def outbox_attachment(name: str, index: int,
                      reviewer: str = auth.ReviewerDep):
    found = mailsink.attachment(_outbox_path(name), index)
    if found is None:
        raise HTTPException(404, "Anhang nicht gefunden")
    filename, _mime, payload = found
    # always a download, never rendered: octet-stream + nosniff
    return Response(
        payload,
        media_type="application/octet-stream",
        headers={
            **_OUTBOX_HEADERS,
            "Content-Disposition": (
                "attachment; filename*=UTF-8''" + quote(filename, safe="")
            ),
        },
    )

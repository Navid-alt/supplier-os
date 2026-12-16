"""Inquiry inbox, manual capture, intake details, attachments, quote exports, and reply proposals."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app import auth, capture, export, intake
from app.classify import reply_proposals
from app.customer_language import customer_language
from app.db import SessionLocal, get_session
from app.inbox_queries import list_inbox_inquiries
from app.models import Inquiry, Quote
from app.pdf import build_quote_pdf
from app.quoting import current_quote
from app.response_schemas import InquiryListItem
from app.review import (
    QUOTE_FILENAME,
    attachment_file,
)
from app.schemas import SenderPatchRequest

router = APIRouter(tags=["inquiries"])


@router.get("/inquiries", response_model=list[InquiryListItem])
def list_inquiries(limit: int = 50, offset: int = 0,
                   session: Session = Depends(get_session),
                   reviewer: str = auth.ReviewerDep):
    return list_inbox_inquiries(session, limit=limit, offset=offset)


@router.post("/inquiries/capture")
async def capture_inquiry(request: Request,
                          reviewer: str = auth.ReviewerDep):
    """M1 capture path: multipart files[] + note + optional sender_email,
    subject, capture_id and inquiry_id -> RFC822 message fed through the
    same ingestion core as the mailbox (app.capture)."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > capture.MAX_CAPTURE_BYTES:
        raise HTTPException(413, "Upload zu groß")
    try:
        form = await request.form(
            max_files=capture.MAX_CAPTURE_FILES + 1, max_fields=20
        )
    except Exception as exc:
        raise HTTPException(400, f"Ungültiger Upload: {exc}") from exc
    try:
        files = []
        for upload in form.getlist("files"):
            if isinstance(upload, str):
                continue
            payload = await upload.read(intake.ATTACHMENT_SIZE_CAP + 1)
            if not payload and not upload.filename:
                continue
            files.append(capture.CaptureFile(
                upload.filename or "datei", upload.content_type or "",
                payload,
            ))

        def field(name: str) -> str | None:
            value = form.get(name)
            return value if isinstance(value, str) else None

        target = field("inquiry_id")
        try:
            target_id = uuid.UUID(target) if target else None
        except ValueError as exc:
            raise HTTPException(422, "Ungültige inquiry_id") from exc
        note = field("note")
        sender_email = field("sender_email")
        subject = field("subject")
        capture_id = field("capture_id")
    finally:
        await form.close()

    def work():
        def submit(session):
            return capture.submit_capture(
                session, reviewer=reviewer, note=note, files=files,
                sender_email=sender_email, subject=subject,
                capture_id=capture_id, inquiry_id=target_id,
            )

        session = SessionLocal()
        try:
            try:
                result = submit(session)
                session.commit()
            except IntegrityError:
                session.rollback()
                result = submit(session)
                session.commit()
            return result
        finally:
            session.close()

    result = await run_in_threadpool(work)
    from app.workers.intake import dispatch

    try:
        stage = await run_in_threadpool(dispatch, result)
    except Exception:
        raise HTTPException(503, {
            "error": "Anfrage gespeichert, Verarbeitung aber nicht "
                     "eingeplant (Warteschlange nicht erreichbar) — "
                     "bitte erneut absenden",
            "inquiry_id": str(result.inquiry_id),
        }) from None
    return {
        "status": result.status,
        "inquiry_id": str(result.inquiry_id),
        "enqueued": stage,
        "duplicate_suspects": result.suspects,
    }


@router.get("/inquiries/{inquiry_id}/intake")
def inquiry_intake(inquiry_id: uuid.UUID,
                   session: Session = Depends(get_session),
                   reviewer: str = auth.ReviewerDep):
    return capture.intake_view(session, inquiry_id)


@router.patch("/inquiries/{inquiry_id}/sender")
def patch_sender(inquiry_id: uuid.UUID, payload: SenderPatchRequest,
                 session: Session = Depends(get_session),
                 reviewer: str = auth.ReviewerDep):
    """Fill in the mail address of an inquiry that has none (phone
    capture, forward without original) — corrected like every edit."""
    out = capture.set_sender(
        session, inquiry_id, str(payload.sender_email or ""), reviewer
    )
    session.commit()
    if out["resumed"]:
        from app.workers.intake import _enqueue_extraction

        try:
            _enqueue_extraction(inquiry_id)
        except Exception:
            out["note"] = (
                "Absender gespeichert, Neuerfassung nicht "
                "eingeplant (Warteschlange nicht erreichbar)"
            )
    return out


@router.get("/inquiries/{inquiry_id}/attachments/{index}")
def inquiry_attachment(inquiry_id: uuid.UUID, index: int,
                       session: Session = Depends(get_session),
                       reviewer: str = auth.ReviewerDep):
    """Stream an archived attachment. Inline only for what the bytes
    prove to be a PDF or raster image; everything else downloads as
    octet-stream."""
    path, filename, media_type, inline = attachment_file(
        session, inquiry_id, index
    )
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }
    if media_type.startswith("image/"):
        headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return FileResponse(
        path,
        media_type=media_type,
        filename=filename,
        headers=headers,
        content_disposition_type="inline" if inline else "attachment",
    )


@router.get("/inquiries/{inquiry_id}/quote.pdf")
def quote_pdf(inquiry_id: uuid.UUID,
              session: Session = Depends(get_session),
              reviewer: str = auth.ReviewerDep):
    inquiry = session.get(Inquiry, inquiry_id)
    quote = current_quote(session, inquiry_id) if inquiry else None
    if inquiry is None or quote is None:
        raise HTTPException(404, "kein Angebot vorhanden")
    pdf = build_quote_pdf(session, inquiry, quote)
    return Response(
        pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'inline; filename="{QUOTE_FILENAME[customer_language(inquiry)]}'
                f'_v{quote.version}.pdf"'
            )
        },
    )


def _export_quote(session: Session, inquiry_id: uuid.UUID,
                  version: int | None, suffix: str) -> Response:
    """ERP handover file for the chosen quote version (default: current)."""
    inquiry = session.get(Inquiry, inquiry_id)
    if inquiry is None:
        raise HTTPException(404, "kein Angebot vorhanden")
    if version is None:
        quote = current_quote(session, inquiry_id)
    else:
        quote = session.execute(select(Quote).where(
            Quote.inquiry_id == inquiry_id, Quote.version == version
        )).scalars().first()
    if quote is None:
        raise HTTPException(404, "kein Angebot vorhanden")
    try:
        spec = export.load_spec()
    except (OSError, ValueError) as exc:
        raise HTTPException(
            500, f"ERP-Export-Konfiguration ungültig: {exc}"
        ) from exc
    rows = export.export_rows(session, inquiry, quote)
    if suffix == "csv":
        body = export.to_csv(rows, spec)
        encoding = str(spec.get("encoding", "utf-8-sig")).lower()
        media = (
            "text/csv; charset="
            + ("utf-8" if encoding.startswith("utf-8") else encoding)
        )
    else:
        body = export.to_xlsx(rows, spec)
        media = (
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    return Response(
        body,
        media_type=media,
        headers={
            "Content-Disposition": (
                'attachment; filename="'
                f'{export.export_filename(inquiry, quote, suffix)}"'
            )
        },
    )


@router.get("/inquiries/{inquiry_id}/quote.csv")
def quote_csv(inquiry_id: uuid.UUID, version: int | None = None,
              session: Session = Depends(get_session),
              reviewer: str = auth.ReviewerDep):
    return _export_quote(session, inquiry_id, version, "csv")


@router.get("/inquiries/{inquiry_id}/quote.xlsx")
def quote_xlsx(inquiry_id: uuid.UUID, version: int | None = None,
               session: Session = Depends(get_session),
               reviewer: str = auth.ReviewerDep):
    return _export_quote(session, inquiry_id, version, "xlsx")


@router.get("/inquiries/{inquiry_id}/reply-proposal")
def reply_proposal(inquiry_id: uuid.UUID,
                   session: Session = Depends(get_session),
                   reviewer: str = auth.ReviewerDep):
    """Classified customer replies as PROPOSALS — the outcome itself
    stays the reviewer's click on /outcome."""
    inquiry = session.get(Inquiry, inquiry_id)
    if inquiry is None:
        raise HTTPException(404, "Vorgang nicht gefunden")
    proposals = reply_proposals(session, inquiry_id)
    return {
        "status": inquiry.status,
        "latest": proposals[-1] if proposals else None,
        "proposals": proposals,
    }

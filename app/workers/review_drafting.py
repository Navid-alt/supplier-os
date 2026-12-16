"""Drafting job for a reviewer-initiated clarification round.

The reviewer's field list goes through the SAME scored path as the gap
engine's rounds (draft_clarification, the draft prompt pack); their
free-text questions are appended verbatim afterwards, never handed to
the model — the pack was scored on field questions only. The inquiry
already sits in awaiting_clarification (the reviewer's own transition);
this job only fills clarification.draft_email, and never over a text a
human wrote meanwhile."""

import uuid

from sqlalchemy import select

from app.clarifications import stale_reason
from app.customer_language import customer_language
from app.db import SessionLocal
from app.drafting import DraftInvalid, draft_clarification
from app.gap_check import load_matrix
from app.models import Clarification, Inquiry, Position
from app.review import append_questions, labeled_matrix, report_from_entries


def draft_reviewer_clarification_job(clarification_id: str):
    session = SessionLocal()
    try:
        clarification = session.get(Clarification,
                                    uuid.UUID(clarification_id))
        if clarification is None or clarification.status != "draft" \
                or clarification.draft_email:
            return f"clarification {clarification_id}: nothing to draft"
        inquiry = session.get(Inquiry, clarification.inquiry_id)
        reason = stale_reason(session, clarification, inquiry)
        if reason is not None:
            # a customer mail re-entered extraction first (or a newer
            # round replaced this one): the positions the reviewer asked
            # about may no longer exist — no model call for a draft that
            # can never be sent
            return (f"clarification {clarification_id}: {reason}, draft "
                    f"stale — not drafted")
        positions = session.execute(
            select(Position).where(Position.inquiry_id == inquiry.id)
            .order_by(Position.line_no)).scalars().all()
        report, questions = report_from_entries(clarification.missing_fields)
        matrix = labeled_matrix(load_matrix(session), positions)
        try:
            draft = draft_clarification(session, inquiry, report, matrix)
        except DraftInvalid:
            session.commit()  # the failed llm_call row stays visible
            raise
        session.commit()  # llm_call row survives whatever happens next

        clarification = session.get(
            Clarification, clarification.id, with_for_update=True,
            populate_existing=True)
        if clarification.status != "draft" or clarification.draft_email:
            session.commit()
            return (f"clarification {clarification_id}: a reviewer wrote "
                    f"the text meanwhile — theirs is kept")
        clarification.draft_email = append_questions(
            draft.body, questions, customer_language(inquiry))
        session.commit()
        return (f"clarification {clarification_id}: reviewer round "
                f"{clarification.round_no} drafted")
    finally:
        session.close()

"""Gap-check stage worker: gap_check -> matching | (draft + wait).

Runs the deterministic engine. Clean -> straight to matching (the matcher
itself is Session 4; inquiries rest there). Gaps or verification items ->
draft a clarification (LLM, schema-gated) that WAITS for human approval —
the inquiry stays in gap_check until the approved draft is actually sent.

Round cap (ratified 2026-07-21): after clarification_max_rounds question
rounds the system stops asking — the inquiry parks in gap_check with
rounds_exhausted in the event detail, visible for a human decision."""

import uuid

from sqlalchemy import select

from app.clarifications import counted_rounds, next_round_no, supersede_unsent
from app.config import settings
from app.db import session_scope
from app.drafting import DraftInvalid, draft_clarification
from app.gap_check import check_positions, load_matrix
from app.models import Clarification, Inquiry, Position
from app.state_machine import S, transition


def _article_identified(session, inquiry, positions) -> dict:
    """{line_no: article_no} for positions whose verbatim text names
    exactly one article of the inquiry's catalog batch (the pinned one
    after a reviewer round, else the active one) — the same exact-hit
    rule the matcher's article layer applies (deterministic, no LLM)."""
    if not any(p.free_text for p in positions):
        return {}
    from app.matching import build_article_index, identified_by_article
    from app.workers.matching import _load_products, pinned_batch
    batch = pinned_batch(session, inquiry)
    if batch is None:
        return {}           # no catalog: nothing identifies, ask as usual
    products = _load_products(session, batch.id)
    article_index = build_article_index(products)
    out = {}
    for position in positions:
        product = identified_by_article(
            position.free_text, products, index=article_index
        )
        if product is not None:
            out[position.line_no] = product["article_no"]
    return out


def run_gap_check(inquiry_id: str):
    with session_scope() as session:
        inquiry = session.get(Inquiry, uuid.UUID(inquiry_id))
        if inquiry is None:
            return f"gap_check {inquiry_id}: not found"
        # every run opens a NEW wait (gap_check is only reached through
        # extracting): a round still unsent from an earlier wait is
        # superseded here, whichever way this run ends. Committed at once
        # — stale never turns fresh, and the row locks must not be held
        # across the drafting call below
        if supersede_unsent(session, inquiry.id):
            session.commit()
        # 'wie letztes Mal': link/flag right after extraction — evidence
        # only, it rides whichever commit this stage makes
        from app.references import resolve_reference
        resolve_reference(session, inquiry)
        positions = session.execute(
            select(Position).where(Position.inquiry_id == inquiry.id)
            .order_by(Position.line_no)).scalars().all()
        if not positions:
            # ZERO extracted positions is not "clean" — it means nothing
            # was understood. Riding on produced an empty quote in
            # in_review that looked like a finished draft. Park exactly
            # like rounds-exhausted: visible, human decides (a reply
            # re-enters extraction, spam gets rejected — both edges are
            # legal from here). Flag-never-guess applies to the whole
            # inquiry, not only to fields.
            transition(session, inquiry, S.AWAITING_CLARIFICATION,
                       actor="worker:gap_check",
                       detail={"no_positions": True})
            session.commit()
            return f"gap_check {inquiry_id}: no positions extracted, parked"

        matrix = load_matrix(session)
        identified = _article_identified(session, inquiry, positions)
        report = check_positions(
            [{"line_no": p.line_no, "product_family": p.product_family,
              "specs": p.specs, "quantity": p.quantity,
              "identified_by": identified.get(p.line_no)}
             for p in positions], matrix)
        extra = ({"identified_by_article": [
            {"line_no": ln, "article_no": art}
            for ln, art in sorted(identified.items())]}
            if identified else {})

        if not report.needs_clarification:
            transition(session, inquiry, S.MATCHING, actor="worker:gap_check",
                       detail={"gaps": 0, **extra})
            session.commit()
            from app.workers.matching import run_matching
            from app.workers.queue import enqueue
            enqueue("matching", run_matching, inquiry_id)
            return f"gap_check {inquiry_id}: clean -> matching"

        from app.intake import unmailable_reason
        reason = unmailable_reason(inquiry.sender_email)
        if reason is not None:
            # nobody to mail (phone capture, forward without original):
            # the gaps are computed and shown, the questions go by phone.
            # A drafted mail here could never be sent — a stuck draft, or
            # a send job dying after its 'sending' claim.
            transition(
                session, inquiry, S.AWAITING_CLARIFICATION,
                actor="worker:gap_check",
                detail={"phone_clarification": True, "reason": reason,
                        "open_gaps": report.missing + report.verify,
                        "unknown_family": report.unknown_family,
                        "note": "Rückfrage telefonisch klären",
                        **extra})
            session.commit()
            return f"gap_check {inquiry_id}: no mailable sender, phone"

        # superseded rounds never reached the customer: not counted
        rounds = counted_rounds(session, inquiry.id)
        if rounds >= settings.clarification_max_rounds:
            transition(
                session, inquiry, S.AWAITING_CLARIFICATION,
                actor="worker:gap_check",
                detail={"rounds_exhausted": True,
                        "open_gaps": report.missing + report.verify,
                        **extra})
            session.commit()
            return f"gap_check {inquiry_id}: rounds exhausted, parked"

        try:
            draft = draft_clarification(session, inquiry, report, matrix)
        except DraftInvalid:
            session.commit()  # the failed llm_call row stays visible
            raise
        session.commit()  # llm_call row survives whatever happens next

        round_no = next_round_no(session, inquiry.id)
        session.add(Clarification(
            inquiry_id=inquiry.id, round_no=round_no,
            missing_fields=(
                [{"line_no": g["line_no"], "field": g["field"],
                  "kind": "missing"} for g in report.missing]
                + [{"line_no": v["line_no"], "field": v["field"],
                    "kind": "verify", "value": v["value"]}
                   for v in report.verify]
                + [{"line_no": ln, "field": "product_family",
                    "kind": "missing"} for ln in report.unknown_family]),
            status="draft",
            draft_email=draft.body,
        ))
        session.commit()
        # inquiry STAYS in gap_check: the draft awaits its human.
        return (f"gap_check {inquiry_id}: round {round_no} drafted "
                f"({len(report.missing)} missing, {len(report.verify)} verify)")

"""Pricing stage worker: pricing -> in_review. Builds quote version 1 via
the shared builder (the same code the review UI's revisions use), then
RESTS the inquiry at in_review for the human."""

import uuid

from sqlalchemy import func, select

from app.db import session_scope
from app.models import Inquiry, QuoteLine
from app.quoting import build_quote
from app.state_machine import S, transition


def carried_overrides(session, inquiry) -> tuple[dict, list]:
    """A pass after a reviewer round builds the NEXT version on top of a
    quote the reviewer already worked on. A manual price describes a
    price for one product on one position: it carries over while that
    position still offers the same product, and is dropped (named in the
    event detail) when the re-match offers another one — the edit_spec
    rule, applied to the round. -> (overrides, dropped line_nos)."""
    from app.models import Position
    from app.quoting import best_candidate, current_quote, inherited_overrides
    previous = current_quote(session, inquiry.id)
    carried = inherited_overrides(session, inquiry.id)
    if previous is None or not carried:
        return {}, []
    offered = {str(line.position_id): line.product_id
               for line in session.execute(select(QuoteLine).where(
                   QuoteLine.quote_id == previous.id)).scalars()}
    keep, dropped = {}, []
    for position_id, override in carried.items():
        position = session.get(Position, uuid.UUID(position_id))
        if position is None:
            continue
        best = best_candidate(session, position.id)
        if best is not None and best.product_id == offered.get(position_id):
            keep[position_id] = override
        else:
            dropped.append(position.line_no)
    return keep, sorted(dropped)


def run_pricing(inquiry_id: str):
    with session_scope() as session:
        inquiry = session.get(Inquiry, uuid.UUID(inquiry_id))
        if inquiry is None:
            return f"pricing {inquiry_id}: not found"
        overrides, dropped = carried_overrides(session, inquiry)
        quote, alerts, unpriced = build_quote(session, inquiry,
                                              overrides=overrides)
        n_lines = session.execute(
            select(func.count()).select_from(QuoteLine)
            .where(QuoteLine.quote_id == quote.id)).scalar_one()
        detail = {"quote_version": quote.version, "lines": n_lines,
                  "unpriced_positions": unpriced}
        if overrides:
            detail["overrides_carried"] = len(overrides)
        if dropped:
            detail["overrides_dropped"] = dropped
        if alerts:
            detail["alerts"] = alerts
        transition(session, inquiry, S.IN_REVIEW, actor="worker:pricing",
                   detail=detail)
        session.commit()
        return (f"priced {inquiry_id}: quote v{quote.version}, {n_lines} "
                f"line(s), {len(alerts)} alert(s), {len(unpriced)} unpriced")

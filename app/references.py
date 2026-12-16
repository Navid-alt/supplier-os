"""'Wie letztes Mal' — resolving the reference extraction detected.

The extractor only READS that the customer points at an earlier order
(references_previous); WHICH one is a deterministic lookup here, run
right after extraction (the gap_check stage, before any draft or match):

  - the customer's (else: the exact sender address's) most recent
    OTHER inquiry whose quote was actually SENT before this inquiry
    arrived — quote.sent_at is stamped only by a real send
  - ties broken by quote version, then inquiry id: identical data,
    identical link, every run
  - found  -> inquiry.references_inquiry_id + an audit event
              'Bezug auf Anfrage … vom … (Angebot vN)'
  - none   -> an audit event flag 'Bezug auf frühere Anfrage, aber
              keine gefunden' — the reviewer searches, the system
              never guesses a nearest match

Informational only: the link changes no price, no match, no state.
Idempotent — a linked inquiry is never re-linked, a none-found flag is
not repeated on every clarification round (only a NEW search basis —
a sender filled in, a customer bound — searches and flags again).
"""


from sqlalchemy import func, select

from app.models import Inquiry, InquiryEvent, Position, Quote, QuoteLine
from app.time_utils import VIENNA

ACTOR = "worker:gap_check"


def _wants_reference(session, inquiry) -> bool:
    """The latest extraction's reading, from its own event detail."""
    event = session.execute(
        select(InquiryEvent)
        .where(InquiryEvent.inquiry_id == inquiry.id,
               InquiryEvent.actor == "worker:extraction")
        .order_by(InquiryEvent.created_at.desc())).scalars().first()
    return bool(event and (event.detail or {}).get("references_previous"))


def _flagged_bases(session, inquiry) -> set:
    """Search bases a none-found flag was already written for. A NEW
    basis (the sender was filled in, a customer got bound) searches and
    may flag again; the same basis never repeats the flag."""
    bases = set()
    for detail in session.execute(
            select(InquiryEvent.detail)
            .where(InquiryEvent.inquiry_id == inquiry.id,
                   InquiryEvent.actor == ACTOR)).scalars():
        reference = (detail or {}).get("reference") or {}
        if reference.get("status") == "none_found":
            bases.add(reference.get("basis"))
    return bases


def previous_quoted(session, inquiry):
    """(previous inquiry, its latest sent quote, basis) or (None, None,
    basis). basis: 'kunde' | 'absender' | None (nothing to search by)."""
    from app.intake import unmailable_reason

    query = (select(Quote, Inquiry)
             .join(Inquiry, Quote.inquiry_id == Inquiry.id)
             .where(Inquiry.id != inquiry.id,
                    Quote.sent_at.is_not(None),
                    Quote.sent_at < inquiry.created_at))
    if inquiry.customer_id is not None:
        query = query.where(Inquiry.customer_id == inquiry.customer_id)
        basis = "kunde"
    elif unmailable_reason(inquiry.sender_email) is None:
        # no customer record: the exact same address is still the same
        # requester — a domain or a name would be a guess
        query = query.where(func.lower(Inquiry.sender_email)
                            == inquiry.sender_email.strip().lower())
        basis = "absender"
    else:
        return None, None, None
    row = session.execute(query.order_by(
        Quote.sent_at.desc(), Quote.version.desc(), Inquiry.id)).first()
    if row is None:
        return None, None, basis
    quote, previous = row
    return previous, quote, basis


def reference_note(previous, quote) -> str:
    day = previous.created_at.astimezone(VIENNA).strftime("%d.%m.%Y")
    return (f"Bezug auf Anfrage {str(previous.id)[:8]} vom {day} "
            f"(Angebot v{quote.version})")


def resolve_reference(session, inquiry) -> dict | None:
    """Link or flag, once. Returns the event detail written, else None.
    The caller's transaction carries the write (same session)."""
    if inquiry.references_inquiry_id is not None \
            or not _wants_reference(session, inquiry):
        return None
    previous, quote, basis = previous_quoted(session, inquiry)
    if previous is not None:
        inquiry.references_inquiry_id = previous.id
        reference = {
            "status": "linked", "inquiry_id": str(previous.id),
            "inquiry_created_at": previous.created_at.isoformat(),
            "quote_id": str(quote.id), "quote_version": quote.version,
            "quote_sent_at": quote.sent_at.isoformat(), "basis": basis,
            "note": reference_note(previous, quote)}
    else:
        if basis in _flagged_bases(session, inquiry):
            return None
        reference = {
            "status": "none_found", "basis": basis,
            "note": ("Bezug auf frühere Anfrage, aber keine gefunden"
                     + ("" if basis else
                        " — kein Kunde/Absender zum Suchen"))}
    detail = {"reference": reference}
    # an audit row, NOT a state change (the _flag_unhandled_reply shape):
    # the reference is evidence for the reviewer, the stage's own
    # transition stays the stage's
    session.add(InquiryEvent(
        inquiry_id=inquiry.id, from_state=inquiry.status,
        to_state=inquiry.status, actor=ACTOR, detail=detail))
    session.flush()
    return detail


def reference_view(session, inquiry) -> dict | None:
    """What the review page shows: the link with the previous quote's
    lines read-only, or the none-found flag, or None."""
    from app.models import CatalogProduct

    if inquiry.references_inquiry_id is None:
        flagged = session.execute(
            select(InquiryEvent.detail)
            .where(InquiryEvent.inquiry_id == inquiry.id,
                   InquiryEvent.actor == ACTOR)
            .order_by(InquiryEvent.created_at.desc())).scalars().all()
        for detail in flagged:
            reference = (detail or {}).get("reference")
            if reference and reference.get("status") == "none_found":
                return {"status": "none_found", "note": reference["note"]}
        return None
    previous = session.get(Inquiry, inquiry.references_inquiry_id)
    if previous is None:
        return None
    quote = session.execute(
        select(Quote).where(Quote.inquiry_id == previous.id,
                            Quote.sent_at.is_not(None))
        .order_by(Quote.sent_at.desc(), Quote.version.desc())
    ).scalars().first()
    lines = []
    if quote is not None:
        for line, line_no, unit in session.execute(
                select(QuoteLine, Position.line_no, Position.unit)
                .join(Position, QuoteLine.position_id == Position.id)
                .where(QuoteLine.quote_id == quote.id)
                .order_by(Position.line_no, QuoteLine.id)).all():
            product = (session.get(CatalogProduct, line.product_id)
                       if line.product_id is not None else None)
            lines.append({
                "line_no": line_no, "unit": unit,
                "article_no": product.article_no if product else None,
                "name": product.name if product else None,
                "quantity": str(line.quantity),
                "unit_price": str(line.unit_price),
                "discount_pct": str(line.discount_pct),
                "line_total": str(line.line_total)})
    return {
        "status": "linked", "inquiry_id": str(previous.id),
        "inquiry_status": previous.status,
        "created_at": previous.created_at.isoformat(),
        "note": reference_note(previous, quote) if quote else None,
        "quote": ({"version": quote.version, "status": quote.status,
                   "sent_at": quote.sent_at.isoformat(),
                   "total_net": (str(quote.total_net)
                                 if quote.total_net is not None else None),
                   "lines": lines} if quote else None)}

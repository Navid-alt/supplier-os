"""The inquiry state machine.

The single connective principle of the system: an inquiry is in exactly one
state, and only this module moves it. Workers and API handlers never write
inquiry.status directly — they call transition(), which:

  1. LOCKS the inquiry row (SELECT ... FOR UPDATE) and re-reads its status,
     so two concurrent workers cannot both pass the legality check. The
     check is made against the database's current truth, not the caller's
     possibly-stale in-memory object.
  2. Validates the move against ALLOWED (illegal moves raise, loudly).
  3. Enforces HUMAN_ONLY edges (a worker can never approve a quote or
     resurrect a rejected inquiry — actor convention: workers use the
     "worker:" prefix, humans are identified by email).
  4. Writes the InquiryEvent row that becomes the audit trail, the KPI
     source, and the compliance evidence — in the caller's
     transaction, so payload writes and the state change commit together.

Locking choice, for the record: pessimistic row locks over optimistic
version counters. At our volume (tens of inquiries/day, seven workers)
lock contention is nonexistent, the code is simpler, and correctness is
unconditional. Revisit only if a customer ever processes thousands/day.
"""

from enum import StrEnum

from sqlalchemy.orm import Session

from app.models import InboundMessage, Inquiry, InquiryEvent


class S(StrEnum):
    RECEIVED = "received"
    PARSING = "parsing"
    EXTRACTING = "extracting"
    GAP_CHECK = "gap_check"
    AWAITING_CLARIFICATION = "awaiting_clarification"
    MATCHING = "matching"
    PRICING = "pricing"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    SENT = "sent"
    WON = "won"
    LOST = "lost"
    REJECTED = "rejected"  # spam / not an inquiry / manually discarded


ALLOWED: dict[S, set[S]] = {
    S.RECEIVED: {S.PARSING, S.REJECTED},
    S.PARSING: {S.EXTRACTING, S.REJECTED},
    S.EXTRACTING: {S.GAP_CHECK},
    S.GAP_CHECK: {S.AWAITING_CLARIFICATION, S.MATCHING},
    # The loop: a clarification reply re-enters extraction (the reply text
    # must itself be parsed and merged), and gap_check may send us back to
    # awaiting_clarification — partial answers open the next round.
    S.AWAITING_CLARIFICATION: {S.EXTRACTING, S.REJECTED},
    S.MATCHING: {S.PRICING},
    S.PRICING: {S.IN_REVIEW},
    # A reviewer can send the inquiry backwards: re-open clarification
    # (they spotted a gap the matrix missed) or discard entirely.
    S.IN_REVIEW: {S.APPROVED, S.AWAITING_CLARIFICATION, S.REJECTED},
    S.APPROVED: {S.SENT},
    S.SENT: {S.WON, S.LOST, S.IN_REVIEW},  # IN_REVIEW = quote revision round
    S.WON: set(),
    S.LOST: set(),
    # Resurrection: a spam misclassification must be recoverable — but only
    # by a human (see HUMAN_ONLY). Without this edge, one wrong intake
    # classification permanently kills a real inquiry.
    S.REJECTED: {S.PARSING},
}

TERMINAL: set[S] = {s for s, targets in ALLOWED.items() if not targets}

# Edges only a human may perform. Workers carry the "worker:" actor prefix;
# everything else (user emails from the review UI) counts as human.
HUMAN_ONLY: set[tuple[S, S]] = {
    (S.IN_REVIEW, S.APPROVED),      # the human gate itself
    (S.REJECTED, S.PARSING),        # resurrection is a human judgment call
    # the reviewer sends a quote-ready inquiry back to the customer with
    # questions (review.request_clarification); no worker takes this edge
    (S.IN_REVIEW, S.AWAITING_CLARIFICATION),
}

WORKER_ACTOR_PREFIX = "worker:"


class IllegalTransition(Exception):
    def __init__(self, from_state: str, to_state: str):
        super().__init__(f"illegal transition: {from_state} -> {to_state}")
        self.from_state = from_state
        self.to_state = to_state


class HumanRequired(Exception):
    def __init__(self, from_state: str, to_state: str, actor: str):
        super().__init__(
            f"transition {from_state} -> {to_state} requires a human actor, "
            f"got {actor!r}"
        )


def can_transition(from_state: str | S, to_state: str | S) -> bool:
    try:
        return S(to_state) in ALLOWED[S(from_state)]
    except (KeyError, ValueError):
        return False


def transition(
    session: Session,
    inquiry: Inquiry,
    to_state: S,
    actor: str,
    detail: dict | None = None,
) -> Inquiry:
    """The only legal way to move an inquiry. Locks the row, validates
    against the locked (current) status, enforces human-only edges, writes
    the event. Caller owns the commit — payload writes and the state
    change share one transaction, and the row lock is held until then."""
    # Flush first: refresh() discards pending in-memory changes on the
    # object, so anything the caller staged (and any prior transition in
    # this transaction) must be written to the DB before we re-read.
    session.flush()
    # Lock + refresh: after this line, inquiry.status is the DB's current
    # truth and no other transaction can move this inquiry until we commit.
    session.refresh(inquiry, with_for_update=True)

    if not can_transition(inquiry.status, to_state):
        raise IllegalTransition(inquiry.status, to_state)

    edge = (S(inquiry.status), S(to_state))
    # Case-insensitive: "Worker:x" must not slip past the human gate.
    if edge in HUMAN_ONLY and actor.lower().startswith(WORKER_ACTOR_PREFIX):
        raise HumanRequired(inquiry.status, to_state, actor)

    event = InquiryEvent(
        inquiry_id=inquiry.id,
        from_state=inquiry.status,
        to_state=to_state.value,
        actor=actor,
        detail=detail,
    )
    inquiry.status = to_state.value
    session.add(event)
    session.flush()  # make this move visible to any further work pre-commit
    return inquiry


def create_inquiry(
    session: Session,
    *,
    actor: str,
    sender_email: str | None = None,
    customer_id=None,
    first_message: InboundMessage | None = None,
    detail: dict | None = None,
    **kwargs,
) -> Inquiry:
    """The only legal way to BIRTH an inquiry: creates it in RECEIVED and
    writes the genesis event (from_state=None) in the same transaction.
    Exists so no caller ever hand-writes the first InquiryEvent — the
    audit trail must be complete from row one. `detail` lets intake attach
    birth evidence (e.g. duplicate-suspicion signals) to the genesis event
    without going around this function."""
    inquiry = Inquiry(
        sender_email=sender_email,
        customer_id=customer_id,
        status=S.RECEIVED.value,
        **kwargs,
    )
    session.add(inquiry)
    session.flush()  # inquiry.id needed for the event row
    session.add(InquiryEvent(
        inquiry_id=inquiry.id,
        from_state=None,
        to_state=S.RECEIVED.value,
        actor=actor,
        detail=detail,
    ))
    if first_message is not None:
        first_message.inquiry_id = inquiry.id
        session.add(first_message)
    return inquiry

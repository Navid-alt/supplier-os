"""The tender-procedure lifecycle (T4, ratified 2026-08-06).

The inquiry state machine's discipline applied to tenders: a procedure
is in exactly one status, and only this module moves it — row lock,
legality check against the DATABASE's current truth, human-only edges,
append-only event trail in the caller's transaction. Deliberately its
own small machine: the inquiry vocabulary is test-pinned and its stages
do not fit a tender's life.

Grouping: notices join a procedure via their source procedure_id where
present; a notice flagged as a cross-source twin joins its original's
procedure; everything else founds its own procedure keyed
"notice:<uuid>". Deterministic and never regrouped retroactively — a
wrong group is visible and fixable, a shifting one is not auditable.

The ENGINE writes verdicts; only a PERSON moves a procedure to
decided_bid / decided_pass. That is the quote pipeline's human gate,
structurally identical.
"""

from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import TenderEvent, TenderNotice, TenderProcedure


class P(StrEnum):
    DISCOVERED = "discovered"
    SCREENED = "screened"
    DOCS_PENDING = "docs_pending"
    ASSESSED = "assessed"
    EXPIRED = "expired"
    DECIDED_BID = "decided_bid"
    DECIDED_PASS = "decided_pass"
    PACKAGE_DRAFT = "package_draft"
    PACKAGE_READY = "package_ready"
    SUBMITTED = "submitted"
    CLOSED = "closed"


ALLOWED: dict[P, set[P]] = {
    P.DISCOVERED: {P.SCREENED, P.CLOSED},
    P.SCREENED: {P.DOCS_PENDING, P.ASSESSED, P.EXPIRED, P.CLOSED},
    P.DOCS_PENDING: {P.ASSESSED, P.EXPIRED, P.CLOSED},
    # re-assessment is legal (new documents, new criteria run) — the
    # verdict columns are overwritten but every run leaves its event
    P.ASSESSED: {P.ASSESSED, P.EXPIRED, P.DECIDED_BID, P.DECIDED_PASS,
                 P.CLOSED},
    # every deadline passed with NO bid decision: the engine's archival
    # finding, not a decision — so it stays reversible (a Fristerstreckung
    # ingested later reopens it) and the only way on to a bid runs back
    # through assessed and its human-only edge
    P.EXPIRED: {P.ASSESSED, P.CLOSED},
    # a human may re-open their own decision while the deadline lives
    P.DECIDED_BID: {P.PACKAGE_DRAFT, P.DECIDED_PASS, P.CLOSED},
    P.DECIDED_PASS: {P.DECIDED_BID, P.CLOSED},
    # T6 submission arc: assembly loops in draft; READY is the human
    # sign-off on the manifest (zero gaps); SUBMITTED records the
    # platform upload the human performed — the system NEVER submits
    P.PACKAGE_DRAFT: {P.PACKAGE_DRAFT, P.PACKAGE_READY,
                      P.DECIDED_PASS, P.CLOSED},
    P.PACKAGE_READY: {P.PACKAGE_DRAFT, P.SUBMITTED, P.CLOSED},
    P.SUBMITTED: {P.CLOSED},
    P.CLOSED: set(),
}

TERMINAL: set[P] = {s for s, targets in ALLOWED.items() if not targets}

HUMAN_ONLY: set[tuple[P, P]] = {
    (P.ASSESSED, P.DECIDED_BID),
    (P.ASSESSED, P.DECIDED_PASS),
    (P.DECIDED_BID, P.DECIDED_PASS),
    (P.DECIDED_PASS, P.DECIDED_BID),
    # abandoning a bid whose package is already being assembled is the
    # same judgment call as any other pass decision — this was the one
    # bid-decision edge the gate did not cover, so a worker actor could
    # walk it (ratified T4-D4: the bid decision is HUMAN-ONLY)
    (P.PACKAGE_DRAFT, P.DECIDED_PASS),
    (P.PACKAGE_DRAFT, P.PACKAGE_READY),   # manifest sign-off
    (P.PACKAGE_READY, P.SUBMITTED),       # the upload record
}

WORKER_ACTOR_PREFIX = "worker:"


class IllegalTransition(Exception):
    def __init__(self, from_status: str, to_status: str):
        super().__init__(
            f"illegal procedure transition: {from_status} -> {to_status}")
        self.from_status = from_status
        self.to_status = to_status


class HumanRequired(Exception):
    def __init__(self, from_status: str, to_status: str, actor: str):
        super().__init__(
            f"procedure transition {from_status} -> {to_status} requires "
            f"a human actor, got {actor!r}")


def can_transition(from_status: str | P, to_status: str | P) -> bool:
    try:
        return P(to_status) in ALLOWED[P(from_status)]
    except (KeyError, ValueError):
        return False


def transition(session: Session, procedure: TenderProcedure, to_status: P,
               actor: str, detail: dict | None = None) -> TenderProcedure:
    """The only legal way to move a procedure. Caller owns the commit."""
    session.flush()
    session.refresh(procedure, with_for_update=True)

    if not can_transition(procedure.status, to_status):
        raise IllegalTransition(procedure.status, to_status)

    edge = (P(procedure.status), P(to_status))
    if edge in HUMAN_ONLY and actor.lower().startswith(WORKER_ACTOR_PREFIX):
        raise HumanRequired(procedure.status, to_status, actor)

    session.add(TenderEvent(
        procedure_id=procedure.id, actor=actor, event="transition",
        from_status=procedure.status, to_status=to_status.value,
        detail=detail or {}))
    procedure.status = to_status.value
    session.flush()
    return procedure


def record_event(session: Session, procedure: TenderProcedure, actor: str,
                 event: str, detail: dict | None = None) -> None:
    """A non-transition fact worth the trail (criteria run, verdict
    computed, document ingested) — append-only, same discipline."""
    session.add(TenderEvent(
        procedure_id=procedure.id, actor=actor, event=event,
        from_status=procedure.status, to_status=procedure.status,
        detail=detail or {}))


def procedure_key_for(notice: TenderNotice) -> str:
    if notice.procedure_id:
        if notice.source == "kerndaten":
            # Kerndaten's procedure_id is OBJECT_CONTRACT/REFERENCE_NUMBER
            # -- the BUYER'S OWN file number ("2026-001"), not a registry-
            # unique id. Two buyers reusing the same reference merged
            # unrelated tenders into one procedure, and a FOREIGN buyer's
            # result notice with the same reference fired a won/lost
            # proposal on our live bid. Scope by buyer; a renamed buyer
            # splitting a procedure is the safe direction (flag-over-
            # merge), silent merging is not. TED/DOEE/eForms ids are
            # registry-unique and stay unscoped.
            from app.normalization import fold_text
            buyer = fold_text(notice.buyer_name or "?")[:60]
            return f"kerndaten:{buyer}:{notice.procedure_id}"[:160]
        return f"{notice.procedure_id}"[:160]
    return f"notice:{notice.id}"


def procedure_for_notice(session: Session, notice: TenderNotice,
                         actor: str) -> TenderProcedure:
    """Find-or-found the procedure a notice belongs to. A cross-source
    twin joins its ORIGINAL's procedure (one real-world procedure, two
    publications). Founding writes the genesis event — the trail is
    complete from row one, like create_inquiry."""
    if notice.cross_source_duplicate_of is not None:
        original = session.get(TenderNotice,
                               notice.cross_source_duplicate_of)
        if original is not None:
            return procedure_for_notice(session, original, actor)
    key = procedure_key_for(notice)
    existing = session.execute(select(TenderProcedure).where(
        TenderProcedure.procedure_key == key)).scalars().first()
    if existing is not None:
        return existing
    procedure = TenderProcedure(
        procedure_key=key, title=notice.title,
        buyer_name=notice.buyer_name, buyer_country=notice.buyer_country,
        status=P.DISCOVERED.value, deadline=notice.deadline,
        deadline_kind=notice.deadline_kind)
    session.add(procedure)
    session.flush()
    session.add(TenderEvent(
        procedure_id=procedure.id, actor=actor, event="founded",
        from_status=None, to_status=P.DISCOVERED.value,
        detail={"founding_notice": str(notice.id),
                "source": notice.source}))
    return procedure

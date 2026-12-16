"""Which clarification round an inquiry is waiting on.

Sendability used to be judged by the inquiry's status alone (gap_check
or awaiting_clarification). A round abandoned while still unsent — a
customer mail or a captured phone answer re-entered extraction before
the reviewer approved it — came back to life as soon as the inquiry was
waiting AGAIN (a newer round, a re-park, a new engine draft): approvable,
sent, and the customer got two question mails, one of them about
positions that had since been re-read. The abandoned row also used up a
round of the cap for good.

Two layers, both here:

- supersede_unsent(): the moment the wait a round was written for ends
  without it being sent, the round moves to the terminal status
  'superseded' — never approvable, never sent, not counted against the
  round cap. Called where a wait ends (intake resume, sender added to a
  phone park, reject) and where a new wait begins (every gap_check run,
  every reviewer request).
- stale_reason(): the send-time predicate every gate applies (approve
  endpoint, send job, send_clarification, the review bundle's flag, the
  reviewer-round drafting job). A round is sendable only while the
  inquiry is waiting on THAT round: it is the inquiry's newest round,
  and either the inquiry sits in gap_check and the round is an engine
  round (drafted there, the send moves the inquiry on), or the inquiry
  sits in awaiting_clarification and the latest move into that state is
  this round's reviewer request. A round that fails it once never passes
  it again, so a gate that finds it stale may supersede it."""

from datetime import datetime, timezone

from sqlalchemy import func, select

from app.models import Clarification, InquiryEvent
from app.state_machine import S

# where an approved clarification may still go out: gap_check (engine
# round; the send moves the inquiry on) or awaiting_clarification (a
# reviewer-initiated round, moved there by the reviewer's request)
SENDABLE_CLARIFICATION_STATES = (S.GAP_CHECK.value,
                                 S.AWAITING_CLARIFICATION.value)
SUPERSEDED = "superseded"
UNSENT = ("draft", "approved")


def supersede_unsent(session, inquiry_id, *, keep=None) -> int:
    """Close every draft/approved round of the inquiry (except `keep`) as
    superseded. Rows are locked, and a row a send job has meanwhile
    claimed ('sending') no longer matches: its outcome is unknown and a
    human resolves it. Caller owns the commit."""
    rows = session.execute(
        select(Clarification)
        .where(Clarification.inquiry_id == inquiry_id,
               Clarification.status.in_(UNSENT))
        .with_for_update()).scalars().all()
    now = datetime.now(timezone.utc)
    closed = 0
    for row in rows:
        if keep is not None and row.id == keep:
            continue
        row.status = SUPERSEDED
        row.closed_at = now
        closed += 1
    if closed:
        session.flush()
    return closed


def supersede(session, clarification) -> None:
    """A gate found this round stale: close it for good (monotonic)."""
    if clarification.status in UNSENT:
        clarification.status = SUPERSEDED
        clarification.closed_at = datetime.now(timezone.utc)


def counted_rounds(session, inquiry_id) -> int:
    """Rounds that count against clarification_max_rounds: everything
    but superseded rows, which never reached the customer."""
    return session.execute(
        select(func.count()).select_from(Clarification)
        .where(Clarification.inquiry_id == inquiry_id,
               Clarification.status != SUPERSEDED)).scalar_one()


def next_round_no(session, inquiry_id) -> int:
    """Round numbers stay unique and ascending across superseded rows."""
    return (session.execute(
        select(func.max(Clarification.round_no))
        .where(Clarification.inquiry_id == inquiry_id)).scalar() or 0) + 1


def _reviewer_request(session, inquiry_id, clarification_id):
    return session.execute(
        select(InquiryEvent)
        .where(InquiryEvent.inquiry_id == inquiry_id,
               InquiryEvent.to_state == S.AWAITING_CLARIFICATION.value,
               InquiryEvent.detail["clarification_id"].astext
               == str(clarification_id))
        .order_by(InquiryEvent.created_at.desc())).scalars().first()


def stale_reason(session, clarification, inquiry) -> str | None:
    """None when the inquiry is waiting on exactly this round, else the
    German reason it can no longer be sent. Judges the round's place in
    the inquiry's life, not the row's own draft/approved/sending state —
    each caller checks that itself."""
    if clarification.status == SUPERSEDED:
        return "die Runde wurde durch einen neueren Stand ersetzt"
    if inquiry.status not in SENDABLE_CLARIFICATION_STATES:
        return f"der Vorgang ist inzwischen im Status {inquiry.status}"
    newest = session.execute(
        select(Clarification.id)
        .where(Clarification.inquiry_id == inquiry.id)
        .order_by(Clarification.round_no.desc(),
                  Clarification.created_at.desc())
        .limit(1)).scalar()
    if newest != clarification.id:
        return "eine neuere Rückfrage-Runde ersetzt diesen Entwurf"
    request = _reviewer_request(session, inquiry.id, clarification.id)
    if inquiry.status == S.GAP_CHECK.value:
        if request is not None:
            return ("die Angaben werden gerade neu gelesen — diese "
                    "Prüfer-Runde gehört zu einem früheren Stand")
        return None
    # awaiting_clarification: the wait must be THIS round's request —
    # no other move into the state since (a park, a newer request). An
    # equal timestamp counts as later: on a tie the round is refused,
    # never sent (flag over guess)
    if request is None:
        return "der Vorgang wartet nicht auf diese Runde"
    since = session.execute(
        select(InquiryEvent.id)
        .where(InquiryEvent.inquiry_id == inquiry.id,
               InquiryEvent.to_state == S.AWAITING_CLARIFICATION.value,
               InquiryEvent.id != request.id,
               InquiryEvent.created_at >= request.created_at)
        .limit(1)).first()
    if since is not None:
        return "der Vorgang wartet nicht auf diese Runde"
    return None

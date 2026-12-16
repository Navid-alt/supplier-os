"""The transition map is the first structural safety net — test it as such."""

from app.models import INQUIRY_STATUSES
from app.state_machine import ALLOWED, HUMAN_ONLY, TERMINAL, S, can_transition


def test_model_and_state_machine_vocabularies_match():
    """The DB CHECK constraint and the state machine must never drift."""
    assert set(INQUIRY_STATUSES) == {s.value for s in S}


def test_every_state_is_reachable_from_received():
    reachable, frontier = {S.RECEIVED}, [S.RECEIVED]
    while frontier:
        for nxt in ALLOWED[frontier.pop()]:
            if nxt not in reachable:
                reachable.add(nxt)
                frontier.append(nxt)
    assert reachable == set(S), f"unreachable states: {set(S) - reachable}"


def test_terminal_states_have_no_exit():
    # REJECTED is deliberately NOT terminal anymore: spam misclassification
    # must be human-recoverable (rejected -> parsing).
    assert {S.WON, S.LOST} == TERMINAL


def test_happy_path_is_legal():
    path = [S.RECEIVED, S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING,
            S.PRICING, S.IN_REVIEW, S.APPROVED, S.SENT, S.WON]
    for a, b in zip(path, path[1:], strict=False):
        assert can_transition(a, b), f"{a} -> {b} should be legal"


def test_clarification_loop_is_legal_and_repeatable():
    assert can_transition(S.GAP_CHECK, S.AWAITING_CLARIFICATION)
    assert can_transition(S.AWAITING_CLARIFICATION, S.EXTRACTING)
    assert can_transition(S.EXTRACTING, S.GAP_CHECK)
    # and round two:
    assert can_transition(S.GAP_CHECK, S.AWAITING_CLARIFICATION)


def test_no_skipping_the_human_gate():
    """Nothing reaches SENT except through APPROVED, and nothing reaches
    APPROVED except through IN_REVIEW — and that edge is human-only."""
    senders = [s for s, targets in ALLOWED.items() if S.SENT in targets]
    assert senders == [S.APPROVED]
    approvers = [s for s, targets in ALLOWED.items() if S.APPROVED in targets]
    assert approvers == [S.IN_REVIEW]
    assert (S.IN_REVIEW, S.APPROVED) in HUMAN_ONLY


def test_reviewer_clarification_edge_is_human_only():
    """in_review -> awaiting_clarification sends a quote-ready inquiry
    back to the customer with questions — a reviewer's call, never a
    worker's (review.request_clarification)."""
    assert can_transition(S.IN_REVIEW, S.AWAITING_CLARIFICATION)
    assert (S.IN_REVIEW, S.AWAITING_CLARIFICATION) in HUMAN_ONLY


def test_resurrection_exists_and_is_human_only():
    assert can_transition(S.REJECTED, S.PARSING)
    assert (S.REJECTED, S.PARSING) in HUMAN_ONLY


def test_illegal_examples():
    assert not can_transition(S.RECEIVED, S.SENT)
    assert not can_transition(S.EXTRACTING, S.PRICING)
    assert not can_transition(S.WON, S.IN_REVIEW)
    assert not can_transition("nonsense", S.SENT)

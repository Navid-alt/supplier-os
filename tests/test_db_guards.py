"""Guards that only a real database can prove: the row-lock fix for the
transition race, the CHECK constraints, server-side timestamp defaults,
the human-only enforcement, and intake idempotency.

Skipped automatically when no database is reachable (pure-logic CI lanes);
the full CI job runs them against a Postgres service container.
"""

import uuid

import pytest
import sqlalchemy
from sqlalchemy import text

from app.db import SessionLocal, engine
from app.models import InboundMessage, Inquiry
from app.state_machine import (
    HumanRequired,
    IllegalTransition,
    S,
    create_inquiry,
    transition,
)

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")


@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def _fresh_inquiry(session, actor="worker:test"):
    inq = create_inquiry(session, actor=actor, sender_email="t@example.com")
    session.commit()
    return inq


def test_stale_object_cannot_double_transition():
    """The race fix: a second session holding a stale view of the inquiry
    must NOT be able to re-apply a transition that already happened."""
    s1, s2 = SessionLocal(), SessionLocal()
    try:
        inq1 = create_inquiry(s1, actor="worker:test", sender_email="r@example.com")
        s1.commit()
        inq2 = s2.get(Inquiry, inq1.id)   # second worker's stale view
        transition(s1, inq1, S.PARSING, actor="worker:a")
        s1.commit()
        # Without the row-lock+refresh, this would pass the legality check
        # against the stale 'received' status and corrupt the trail.
        with pytest.raises(IllegalTransition):
            transition(s2, inq2, S.PARSING, actor="worker:b")
        s2.rollback()
    finally:
        s1.close()
        s2.close()


def test_check_constraint_blocks_invented_status(session):
    inq = _fresh_inquiry(session)
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        session.execute(
            text("UPDATE inquiry SET status='bogus' WHERE id=:id"),
            {"id": str(inq.id)},
        )
    session.rollback()


def test_server_default_timestamps_for_raw_sql(session):
    cid = str(uuid.uuid4())
    session.execute(
        text("INSERT INTO customer (id, name) VALUES (:id, 'RawSQL GmbH')"),
        {"id": cid},
    )
    created = session.execute(
        text("SELECT created_at FROM customer WHERE id=:id"), {"id": cid}
    ).scalar_one()
    assert created is not None
    session.rollback()


def test_worker_cannot_approve(session):
    inq = _fresh_inquiry(session)
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING,
               S.PRICING, S.IN_REVIEW):
        transition(session, inq, to, actor="worker:test")
    session.commit()
    with pytest.raises(HumanRequired):
        transition(session, inq, S.APPROVED, actor="worker:rogue")
    session.rollback()
    with pytest.raises(HumanRequired):  # case tricks don't open the gate
        transition(session, inq, S.APPROVED, actor="Worker:rogue")
    session.rollback()
    transition(session, inq, S.APPROVED, actor="reviewer@example.com")
    session.commit()


def test_duplicate_message_id_rejected(session):
    inq = _fresh_inquiry(session)
    mid = f"<{uuid.uuid4()}@dup.example>"
    session.add(InboundMessage(inquiry_id=inq.id, message_id_header=mid))
    session.commit()
    session.add(InboundMessage(inquiry_id=inq.id, message_id_header=mid))
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        session.commit()
    session.rollback()

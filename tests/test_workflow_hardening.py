"""Regression tests for workflow correctness, locking, and worker containment."""

import imaplib
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

import app.mailer as mailer_mod
from app.config import settings
from app.db import SessionLocal
from app.models import (
    Clarification,
    FollowUp,
    Inquiry,
    OutboundMessage,
    Quote,
    TenderCriterion,
    TenderEvent,
    TenderNotice,
    TenderProcedure,
)
from app.pricing import price_line
from app.review_queries import review_bundle
from app.workers import extraction, gap_check, matching, parsing
from app.workers import intake as intake_worker
from app.workers import pricing as pricing_worker
from tests.test_review_api import DB, REVIEWER, FakeSMTP, reviewed_inquiry

db = pytest.mark.skipif(not DB, reason="no database reachable")


def test_pricing_float_quantity_does_not_miss_staffel_tier():
    """Float 10.1 must convert via str() so Decimal(10.1) never undershoots."""
    product = SimpleNamespace(
        id=uuid.uuid4(),
        article_no="AK-65",
        rabattgruppe="12",
        product_family="absperrklappe",
        list_price=Decimal("100.00"),
        cost_price=Decimal("40.00"),
        currency="EUR",
    )
    rule = SimpleNamespace(
        name="Staffel 10.1",
        rule_type="quantity_break",
        customer_id=None,
        active=True,
        version=1,
        valid_from=None,
        valid_until=None,
        created_at=datetime.now(timezone.utc),
        params={"tiers": [{"min_qty": "10.1", "discount_pct": "10"}]},
    )
    priced = price_line(product, 10.1, [rule])
    assert priced.discount_pct == Decimal("10.00")
    assert priced.line_total == Decimal("909.00")


def test_poll_intake_contains_malformed_fetch_and_dispatch_failure(monkeypatch):
    """Malformed fetch payload and dispatch error must not abort later mail."""
    captured_timeouts = []
    seen = []
    dispatched = []

    class FakeIMAP:
        def __call__(self, host, port, timeout=None):
            captured_timeouts.append(timeout)
            return self

        def login(self, *a):
            pass

        def select(self, *a):
            pass

        def logout(self):
            pass

        def search(self, *a):
            return "OK", [b"1 2 3"]

        def fetch(self, num, what):
            if num == b"1":
                return "OK", [None]  # expunged / malformed payload
            return "OK", [(b"hdr", f"msg-{num.decode()}".encode())]

        def store(self, num, *a):
            seen.append(num)

    monkeypatch.setattr(settings, "imap_host", "imap.test.invalid")
    monkeypatch.setattr(intake_worker.imaplib, "IMAP4_SSL", FakeIMAP())
    monkeypatch.setattr(intake_worker, "_reschedule", lambda: None)

    class DummySession:
        def commit(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(intake_worker, "SessionLocal", lambda: DummySession())
    monkeypatch.setattr(
        intake_worker,
        "ingest_eml",
        lambda session, raw: SimpleNamespace(raw=raw),
    )

    def flaky_dispatch(result):
        if result.raw == b"msg-2":
            raise ConnectionError("redis blip")
        dispatched.append(result.raw)

    monkeypatch.setattr(intake_worker, "dispatch", flaky_dispatch)

    with pytest.raises(intake_worker.IntakeBatchError) as exc_info:
        intake_worker.poll_intake()

    assert captured_timeouts == [intake_worker.IMAP_TIMEOUT_SECONDS]
    assert dispatched == [b"msg-3"]
    assert seen == [b"3"]
    assert "1 message(s) processed, 2 failed" in str(exc_info.value)


def test_poll_intake_breaks_on_fatal_imap_abort(monkeypatch):
    """A dropped IMAP socket must stop the batch instead of failing N times."""
    fetched_nums = []

    class DroppingIMAP:
        def __call__(self, *a, **k):
            return self

        def login(self, *a):
            pass

        def select(self, *a):
            pass

        def logout(self):
            pass

        def search(self, *a):
            return "OK", [b"1 2 3"]

        def fetch(self, num, what):
            fetched_nums.append(num)
            raise imaplib.IMAP4.abort("socket closed")

    monkeypatch.setattr(settings, "imap_host", "imap.test.invalid")
    monkeypatch.setattr(intake_worker.imaplib, "IMAP4_SSL", DroppingIMAP())
    monkeypatch.setattr(intake_worker, "_reschedule", lambda: None)

    with pytest.raises(intake_worker.IntakeBatchError) as exc_info:
        intake_worker.poll_intake()

    assert fetched_nums == [b"1"]
    assert "0 message(s) processed, 1 failed" in str(exc_info.value)


def test_poll_intake_contains_nonfatal_store_error(monkeypatch):
    """A per-message IMAP4.error on STORE must not abort later messages."""
    seen = []

    class FlakyStoreIMAP:
        def __call__(self, *a, **k):
            return self

        def login(self, *a):
            pass

        def select(self, *a):
            pass

        def logout(self):
            pass

        def search(self, *a):
            return "OK", [b"1 2"]

        def fetch(self, num, what):
            return "OK", [(b"hdr", f"msg-{num.decode()}".encode())]

        def store(self, num, *a):
            if num == b"1":
                raise imaplib.IMAP4.error("NO message expunged")
            seen.append(num)

    monkeypatch.setattr(settings, "imap_host", "imap.test.invalid")
    monkeypatch.setattr(intake_worker.imaplib, "IMAP4_SSL", FlakyStoreIMAP())
    monkeypatch.setattr(intake_worker, "_reschedule", lambda: None)

    class DummySession:
        def commit(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(intake_worker, "SessionLocal", lambda: DummySession())
    monkeypatch.setattr(
        intake_worker, "ingest_eml", lambda session, raw: SimpleNamespace(raw=raw)
    )
    monkeypatch.setattr(intake_worker, "dispatch", lambda result: None)

    with pytest.raises(intake_worker.IntakeBatchError) as exc_info:
        intake_worker.poll_intake()

    assert seen == [b"2"]
    assert "1 message(s) processed, 1 failed" in str(exc_info.value)


@db
def test_workers_handle_missing_inquiry_cleanly():
    """Purged inquiries must exit cleanly instead of throwing AttributeError."""
    missing = str(uuid.uuid4())
    assert "not found" in parsing.parse_inquiry(missing)
    assert "not found" in extraction.extract_inquiry(missing)
    assert "not found" in gap_check.run_gap_check(missing)
    assert "not found" in matching.run_matching(missing)
    assert "not found" in pricing_worker.run_pricing(missing)


@db
def test_review_bundle_rounds_used_excludes_superseded():
    """Superseded clarification rounds must not count toward UI rounds_used."""
    session = SessionLocal()
    try:
        iid = reviewed_inquiry(session)
        session.add(
            Clarification(
                inquiry_id=iid,
                round_no=1,
                status="superseded",
                missing_fields=[{"field": "dn"}],
            )
        )
        session.add(
            Clarification(
                inquiry_id=iid,
                round_no=2,
                status="sent",
                missing_fields=[{"field": "pn"}],
            )
        )
        session.commit()
        data = review_bundle(session, iid)
        assert data["clarification_options"]["rounds_used"] == 1
    finally:
        session.close()


@db
def test_run_llm_criteria_ignores_null_notice_id_in_not_in(monkeypatch):
    """A NULL notice_id on an LLM row must not make SQL NOT IN return 0 rows."""
    from app.tenders import assess as assess_mod

    session = SessionLocal()
    notice_id = None
    procedure_id = None
    null_row_id = None
    try:
        procedure = TenderProcedure(
            procedure_key=f"null-guard-{uuid.uuid4().hex[:10]}",
            title="Test Valve Tender",
        )
        session.add(procedure)
        session.flush()
        procedure_id = procedure.id
        null_row = TenderCriterion(
            procedure_id=procedure.id,
            notice_id=None,
            document_id=None,
            extraction_run=uuid.uuid4(),
            binds="bidder",
            source_tier="notice-prose",
            extraction="llm",
            family="sonstig",
            verbatim_quote="orphan",
        )
        notice = TenderNotice(
            source="ted",
            source_notice_id=f"null-guard-{uuid.uuid4().hex[:10]}",
            title="Test Valve Tender",
            relevance_score=50,
            relevance_reasons="test",
            relevant=True,
        )
        session.add_all([null_row, notice])
        session.flush()
        null_row_id = null_row.id
        notice_id = notice.id
        block = TenderCriterion(
            procedure_id=procedure.id,
            notice_id=notice.id,
            document_id=None,
            extraction_run=uuid.uuid4(),
            binds="bidder",
            source_tier="notice-prose",
            extraction="deterministic",
            family="sonstig",
            verbatim_quote="ISO 9001 erforderlich",
        )
        session.add(block)
        session.commit()

        seen_quotes = []

        def fake_extract(sess, quote, **kwargs):
            seen_quotes.append(quote)
            return SimpleNamespace(criteria=[], llm_call_id=None)

        monkeypatch.setattr(
            "app.tenders.llm_extract.extract_criteria", fake_extract
        )
        monkeypatch.setattr(
            assess_mod,
            "assess_procedure",
            lambda *a, **k: SimpleNamespace(verdict="go", reasons=[]),
        )
        stats = assess_mod.run_llm_criteria(
            session, limit=5, notice_ids=[notice.id]
        )
        assert stats["blocks"] == 1
        assert seen_quotes == ["ISO 9001 erforderlich"]
    finally:
        session.rollback()
        if procedure_id is not None:
            session.query(TenderEvent).filter(
                TenderEvent.procedure_id == procedure_id
            ).delete()
        if notice_id is not None:
            session.query(TenderCriterion).filter(
                TenderCriterion.notice_id == notice_id
            ).delete()
            session.query(TenderNotice).filter(
                TenderNotice.id == notice_id
            ).delete()
        if null_row_id is not None:
            session.query(TenderCriterion).filter(
                TenderCriterion.id == null_row_id
            ).delete()
        if procedure_id is not None:
            session.query(TenderProcedure).filter(
                TenderProcedure.id == procedure_id
            ).delete()
        session.commit()
        session.close()


@db
def test_approve_and_send_preserves_sent_when_schedule_followups_fails(
    monkeypatch,
):
    """A DB failure in schedule_followups must never roll back a sent quote
    or expire the returned quote/outbound objects."""
    from sqlalchemy import inspect as sa_inspect

    from app.review import approve_and_send

    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []
    monkeypatch.setattr(
        "app.followups.schedule_followups",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("followup db down")),
    )

    session = SessionLocal()
    try:
        iid = reviewed_inquiry(session)
        quote, outbound = approve_and_send(session, iid, REVIEWER)
        # Returned objects must stay unexpired in caller's session
        assert "version" not in sa_inspect(quote).expired_attributes
        assert (
            "message_id_header" not in sa_inspect(outbound).expired_attributes
        )
        assert quote.version >= 1
        assert outbound.message_id_header
        session.expire_all()
        inq = session.get(Inquiry, iid)
        assert inq is not None and inq.status == "sent"
        assert session.get(Quote, quote.id).status == "sent"
        assert session.get(OutboundMessage, outbound.id) is not None
        assert len(FakeSMTP.sent) == 1
    finally:
        session.close()


@db
def test_approve_and_send_stamps_only_unscheduled_tail(monkeypatch):
    """If enqueue_at fails on touch #2, touch #1 must NOT be stamped failed."""
    from app.review import approve_and_send

    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []

    calls = {"n": 0}

    def flaky_enqueue(*a, **k):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise RuntimeError("redis down mid-loop")

    monkeypatch.setattr("app.workers.queue.enqueue_at", flaky_enqueue)

    session = SessionLocal()
    try:
        iid = reviewed_inquiry(session)
        quote, _ = approve_and_send(session, iid, REVIEWER)
        session.expire_all()
        touches = session.execute(
            select(FollowUp)
            .where(FollowUp.quote_id == quote.id)
            .order_by(FollowUp.touch_no)
        ).scalars().all()
        assert len(touches) >= 2
        assert touches[0].outcome is None
        for pending in touches[1:]:
            assert pending.outcome == "nicht eingeplant: RuntimeError"
    finally:
        session.close()


def test_article_index_stateless_and_deduplicates_near_hits():
    """ArticleIndex must store only offsets (no global cache) and deduplicate
    repeated near-miss tokens for the same product."""
    import app.matching as matching_mod
    from app.matching import (
        _article_hits,
        build_article_index,
        match_position,
    )

    assert not hasattr(matching_mod, "_INDEX_CACHE")
    p1 = {
        "id": uuid.uuid4(),
        "article_no": "AK-99100-16",
        "name": "Absperrklappe DN100",
        "product_family": "absperrklappe",
        "attributes": {"dn": 100, "pn": 16},
    }
    products = [p1]
    index = build_article_index(products)
    assert all(
        isinstance(i, int) for offsets in index.single.values() for i in offsets
    )

    # Two distinct 1-edit typos for the same article in one text -> 1 near hit
    exact, near = _article_hits(
        "Bitte AK-99101-16 oder AK-99102-16 anbieten", products, index=index
    )
    assert exact == []
    assert len(near) == 1
    assert near[0][1]["id"] == p1["id"]

    pos = {
        "line_no": 1,
        "free_text": "Bitte AK-99100-16 liefern",
        "product_family": "absperrklappe",
        "specs": {"dn": 100, "pn": 16},
        "uncertain": {},
    }
    res_indexed = match_position(pos, products, index=index)
    res_plain = match_position(pos, products)
    assert res_indexed == res_plain
    assert res_indexed.chosen is not None
    assert res_indexed.chosen.product_id == p1["id"]


def test_quoting_candidate_and_cost_helpers_preserve_semantics():
    """Preloaded candidate & cost helpers must match DB query semantics."""
    from app.quoting import (
        _cost_from_parts,
        best_candidate_from_rows,
        excluded_count_from_rows,
    )

    c_excl = SimpleNamespace(rank=1, layer="ausgeschlossen", chosen=False)
    c_ok = SimpleNamespace(rank=2, layer="attribute", chosen=False)
    c_chosen_excl = SimpleNamespace(rank=3, layer="ausgeschlossen", chosen=True)

    assert best_candidate_from_rows([c_excl]) is None
    assert excluded_count_from_rows([c_excl, c_ok, c_chosen_excl]) == 2
    assert best_candidate_from_rows([c_excl, c_ok]) is c_ok
    assert best_candidate_from_rows([c_excl, c_ok, c_chosen_excl]) is c_chosen_excl

    # Zero snapshot cost must still be treated as absent (not EUR 0.00 cost)
    zero_prod = SimpleNamespace(cost_price=Decimal("0.00"))
    assert _cost_from_parts(zero_prod, None, None) is None


@db
def test_review_bundle_uses_zero_extra_queries_per_unpriced_position():
    """review_bundle must not issue per-position best/excluded queries."""
    from sqlalchemy import event

    from app.models import Position
    from app.state_machine import S, create_inquiry, transition

    session = SessionLocal()
    try:
        inq = create_inquiry(
            session, actor="worker:test",
            sender_email=f"q@{uuid.uuid4().hex[:8]}-perf.example",
        )
        for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING,
                   S.PRICING, S.IN_REVIEW):
            transition(session, inq, to, actor="worker:test")
        for line_no in range(1, 9):
            session.add(Position(
                inquiry_id=inq.id, line_no=line_no, quantity=5, unit="Stk",
                product_family="absperrklappe", free_text=f"Pos {line_no}",
                specs={"dn": 65}, confidence={"dn": 0.9},
            ))
        session.commit()

        queries = []

        def _count(conn, cursor, statement, params, context, executemany):
            queries.append(statement)

        bind = session.get_bind()
        event.listen(bind, "before_cursor_execute", _count)
        try:
            bundle = review_bundle(session, inq.id)
        finally:
            event.remove(bind, "before_cursor_execute", _count)

        assert len(bundle["positions"]) == 8
        # Constant query count (~13), nowhere near 13 + 2*8 = 29
        assert len(queries) <= 18
    finally:
        session.close()


@db
def test_quote_email_body_handles_nullable_product_id():
    """quote_email_body must fall back cleanly when QuoteLine.product_id is None."""
    from app.models import Position, QuoteLine
    from app.quoting import quote_email_body
    from app.state_machine import create_inquiry

    session = SessionLocal()
    try:
        inq = create_inquiry(
            session, actor="worker:test",
            sender_email=f"n@{uuid.uuid4().hex[:8]}-nullprod.example",
        )
        pos = Position(
            inquiry_id=inq.id, line_no=1, quantity=2, unit="Stk",
            product_family="absperrklappe",
            free_text="Sonderarmatur DN80",
            specs={"dn": 80}, confidence={"dn": 1.0},
        )
        session.add(pos)
        session.flush()
        quote = Quote(
            inquiry_id=inq.id, version=1, status="draft",
            total_net=Decimal("200.00"),
        )
        session.add(quote)
        session.flush()
        session.add(QuoteLine(
            quote_id=quote.id, position_id=pos.id, product_id=None,
            quantity=Decimal("2"), unit_price=Decimal("100.00"),
            discount_pct=Decimal("0.00"), line_total=Decimal("200.00"),
        ))
        session.flush()

        body = quote_email_body(session, inq, quote)
        assert "Sonderarmatur DN80" in body
        assert "200,00 EUR" in body
    finally:
        session.rollback()
        session.close()

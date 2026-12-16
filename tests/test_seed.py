"""Seed must stay runnable after every schema change (repo rule) —
including against a DIRTY dev DB where tests or live runs left rows in
tables that reference what seed wipes (follow_up -> quote, correction ->
inquiry) and where real catalog batches coexist with the seed batch
(pinned by tender_position since T3). Broken here = broken "make seed".

Skipped automatically when no database is reachable.
"""

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.db import SessionLocal, engine
from app.models import (
    STAFF_REPLY_CHANNEL,
    CatalogImportBatch,
    CatalogProduct,
    Correction,
    FieldRequirement,
    FollowUp,
    InboundMessage,
    Quote,
)
from app.state_machine import create_inquiry
from scripts.seed import seed

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")


def _dirty_rows(session):
    """Rows in the referencing tables seed's original wipe list missed."""
    inq = create_inquiry(session, actor="worker:test",
                         sender_email="seed-dirty@example.com")
    quote = Quote(inquiry_id=inq.id, version=1, total_net=Decimal("1.00"))
    session.add(quote)
    session.flush()
    session.add(FollowUp(
        quote_id=quote.id, touch_no=1,
        due_at=datetime.now(timezone.utc) + timedelta(days=3)))
    session.add(Correction(
        inquiry_id=inq.id, entity="position", record_id=uuid.uuid4(),
        field="dn", old_value="50", new_value="65",
        actor="test@example.com", stage="in_review"))
    # rows the merged workstreams add: a 'wie letztes Mal' self-reference
    # between inquiries and a staff reply recorded without an inquiry
    later = create_inquiry(session, actor="worker:test",
                           sender_email="seed-dirty@example.com")
    later.references_inquiry_id = inq.id
    session.add(InboundMessage(
        channel=STAFF_REPLY_CHANNEL, sender_email="staff@example.com",
        message_id_header=f"<{uuid.uuid4()}@seed-dirty>"))
    session.commit()


def test_seed_survives_dirty_db_and_is_idempotent():
    s = SessionLocal()
    try:
        _dirty_rows(s)
    finally:
        s.close()

    seed()
    seed()  # idempotent
    s = SessionLocal()
    try:
        # the merged matrix: quantity + optional temperatur rows included
        rows = s.execute(select(FieldRequirement)).scalars().all()
        assert len(rows) == 16
        assert {(r.product_family, r.field_name) for r in rows} >= {
            ("absperrklappe", "quantity"), ("kugelhahn", "temperatur")}
    finally:
        s.close()

    s = SessionLocal()
    try:
        batches = s.execute(
            select(CatalogImportBatch).where(
                CatalogImportBatch.source_filename == "katalog_2026_07.xlsx")
        ).scalars().all()
        assert len(batches) == 1
        n = s.execute(
            select(CatalogProduct).where(
                CatalogProduct.import_batch_id == batches[0].id)
        ).scalars().all()
        assert len(n) == 44
    finally:
        s.close()


def test_seed_preserves_foreign_batches_and_ids():
    """Real imported batches (DATANORM) and the seed batch's own product
    ids must survive a re-seed: tender_position pins match_batch_id by FK
    and product ids inside its match JSONB."""
    s = SessionLocal()
    try:
        foreign = CatalogImportBatch(
            source_filename=f"DATANORM test-{uuid.uuid4().hex[:8]}.001",
            active=False)
        s.add(foreign)
        s.flush()
        s.add(CatalogProduct(
            import_batch_id=foreign.id, article_no="X-1", name="Fremdartikel",
            product_family="kugelhahn", attributes={"dn": 15},
            list_price=Decimal("1.00")))
        s.commit()
        foreign_id = foreign.id

        seed_batch = s.execute(
            select(CatalogImportBatch).where(
                CatalogImportBatch.source_filename == "katalog_2026_07.xlsx")
        ).scalars().first()
        ids_before = None
        if seed_batch is not None:
            ids_before = {p.article_no: p.id for p in s.execute(
                select(CatalogProduct).where(
                    CatalogProduct.import_batch_id == seed_batch.id)
            ).scalars()}
            seed_batch_id = seed_batch.id
    finally:
        s.close()

    seed()

    s = SessionLocal()
    try:
        assert s.get(CatalogImportBatch, foreign_id) is not None
        assert s.execute(
            select(CatalogProduct).where(
                CatalogProduct.import_batch_id == foreign_id)
        ).scalars().first() is not None

        if ids_before:
            ids_after = {p.article_no: p.id for p in s.execute(
                select(CatalogProduct).where(
                    CatalogProduct.import_batch_id == seed_batch_id)
            ).scalars()}
            assert ids_after == ids_before

        # cleanup our foreign batch (nothing references it)
        s.execute(text("DELETE FROM catalog_product WHERE import_batch_id=:b"),
                  {"b": str(foreign_id)})
        s.execute(text("DELETE FROM catalog_import_batch WHERE id=:b"),
                  {"b": str(foreign_id)})
        s.commit()
    finally:
        s.close()


def test_seed_keeps_llm_calls_that_belong_to_no_inquiry():
    """Eval and tender calls (inquiry_id NULL) are the only record of a
    live qualification run's outputs; the seed wiped them with the dev
    inquiries, so a grader change could no longer be re-checked."""
    from app.models import LlmCall

    s = SessionLocal()
    try:
        keep = LlmCall(task="tender_draft", inquiry_id=None,
                       response_text="{}", success=True)
        s.add(keep)
        s.commit()
        keep_id = keep.id
    finally:
        s.close()

    seed()

    s = SessionLocal()
    try:
        assert s.get(LlmCall, keep_id) is not None
        s.execute(text("DELETE FROM llm_call WHERE id=:i"),
                  {"i": str(keep_id)})
        s.commit()
    finally:
        s.close()

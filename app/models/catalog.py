"""Catalog batch, product, match candidate, price rule, and cost-price ORM models."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import (
    Base,
    PKMixin,
    utcnow,
)

if TYPE_CHECKING:
    from app.models.inquiry import Position

# --------------------------------------------------------------------------
# Catalog & matching
# --------------------------------------------------------------------------

class CatalogImportBatch(PKMixin, Base):
    __tablename__ = "catalog_import_batch"

    source_filename: Mapped[str] = mapped_column(String(255))
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text)


class CatalogProduct(PKMixin, Base):
    __tablename__ = "catalog_product"

    import_batch_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("catalog_import_batch.id"), index=True
    )
    article_no: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    product_family: Mapped[str | None] = mapped_column(String(64), index=True)
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict)
    list_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    # Einkaufspreis — the margin-floor alert's denominator. Migration #003.
    # A snapshot of what the import file said; pricing consults the
    # newer of this and the catalog_cost_price overlay (see pricing.py).
    cost_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    # Rabattgruppe as the supplier file names it (DATANORM A-record field
    # 10, ERP exports' discount-group column): the scope key of
    # rabattgruppe_discount rules. A column, not an attribute — the
    # matcher names differing attributes in open sets, and a discount
    # group is commercial, not a product property.
    rabattgruppe: Mapped[str | None] = mapped_column(String(32), index=True)
    # Mengeneinheit as the file names it (PCE, Stk, m, ...) — carried
    # into the ERP handover file.
    unit: Mapped[str | None] = mapped_column(String(16))
    # embedding vector(N) deferred with the semantic matcher layer: built
    # as a measured mini-project when a real pilot catalog exists
    # (founder-ratified 2026-07-22)

    __table_args__ = (
        Index("ix_catalog_product_attributes", "attributes", postgresql_using="gin"),
    )


class MatchCandidate(PKMixin, Base):
    __tablename__ = "match_candidate"

    position_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("position.id"), index=True)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("catalog_product.id"))
    rank: Mapped[int] = mapped_column(Integer)
    score: Mapped[float] = mapped_column()
    layer: Mapped[str] = mapped_column(String(16))  # exact | rule | semantic
    reasoning: Mapped[str] = mapped_column(Text)    # D3: written at creation, never regenerated
    chosen: Mapped[bool] = mapped_column(Boolean, default=False)

    position: Mapped["Position"] = relationship(back_populates="match_candidates")
    product: Mapped[CatalogProduct] = relationship()


# --------------------------------------------------------------------------
# Pricing & cost rules
# --------------------------------------------------------------------------

class PriceRule(PKMixin, Base):
    """Versioned, never mutated: supersede by inserting a new version."""
    __tablename__ = "price_rule"

    name: Mapped[str] = mapped_column(String(255))
    rule_type: Mapped[str] = mapped_column(String(32))
    # one of pricing.EVALUATED_TYPES; scope keys live in params (see
    # pricing.py) — no CHECK: an unknown type is ALERTED at pricing time
    # instead of blocking a migration on a live database
    params: Mapped[dict] = mapped_column(JSONB)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customer.id"))
    version: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CatalogCostPrice(PKMixin, Base):
    """Einkaufspreis overlay keyed by article_no — INSERT-only, never
    mutated: a new EK list inserts new rows, the newest row with
    valid_from <= now wins. Catalog batches stay immutable and pinned;
    purchase prices change far more often than catalogs and usually
    arrive as their own ERP export, so they get their own versioned
    channel instead of forcing a new batch per EK update."""
    __tablename__ = "catalog_cost_price"

    article_no: Mapped[str] = mapped_column(String(64), index=True)
    cost_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now())
    source_filename: Mapped[str | None] = mapped_column(String(255))
    # one id per loader run: a whole EK list is traceable as a unit
    import_run: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))

    __table_args__ = (
        CheckConstraint("cost_price >= 0", name="ck_catalog_cost_price_nonneg"),
    )

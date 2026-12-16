"""Prompt version, LLM call, eval, KPI snapshot/baseline, and shadow-mode ORM models."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import text as sqltext
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    Base,
    PKMixin,
)


class PromptVersion(PKMixin, Base):
    """A task never has 'a prompt' — it has a pack keyed (task, model, version).
    Empty at foundation time, on purpose."""
    __tablename__ = "prompt_version"

    task: Mapped[str] = mapped_column(String(32))     # extract | draft | classify
    model: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    template: Mapped[str] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=False)

    __table_args__ = (UniqueConstraint("task", "model", "version"),)


class LlmCall(PKMixin, Base):
    __tablename__ = "llm_call"

    prompt_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("prompt_version.id")
    )
    inquiry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inquiry.id"), index=True
    )
    task: Mapped[str] = mapped_column(String(32))
    # LLM_PROVIDER at call time; 'recorded' = answered from a recording of
    # an earlier live run (demo), never a model call (migration a3d5e7f9b1c2)
    provider: Mapped[str | None] = mapped_column(String(32))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    request_uri: Mapped[str | None] = mapped_column(String(512))  # full payload on disk
    response_text: Mapped[str | None] = mapped_column(Text)
    success: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str | None] = mapped_column(Text)
    # DSGVO hook: response_text/request payloads hold inquiry content;
    # scrubbed past retention, token/latency/success stats kept.
    redacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GoldenCase(PKMixin, Base):
    __tablename__ = "golden_case"

    name: Mapped[str] = mapped_column(String(255), unique=True)
    input_kind: Mapped[str] = mapped_column(String(32))  # email|excel|pdf|scan|photo
    source_uri: Mapped[str] = mapped_column(String(512))
    ground_truth: Mapped[dict] = mapped_column(JSONB)
    # {family, positions: [{specs, quantity}], gaps: [...], match_article_no}
    tags: Mapped[dict | None] = mapped_column(JSONB)     # ["multi-position", "ocr"]
    origin: Mapped[str] = mapped_column(String(16), default="synthetic")
    # synthetic | redacted_real


class EvalRun(PKMixin, Base):
    __tablename__ = "eval_run"

    task: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(64))
    prompt_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("prompt_version.id")
    )
    git_sha: Mapped[str | None] = mapped_column(String(40))
    scores: Mapped[dict] = mapped_column(JSONB)     # per-field aggregate accuracy
    per_case: Mapped[dict] = mapped_column(JSONB)   # case name -> field-level diffs
    case_count: Mapped[int] = mapped_column(Integer)


KPI_SNAPSHOT_KINDS = ("cumulative", "monthly")


class KpiSnapshot(PKMixin, Base):
    """cumulative = the weekly chain (period_start = first inquiry ever);
    monthly = one calendar month (Europe/Vienna), written on the 1st
    with its archived PDF (report_ref, relative raw-store ref) — at most
    one per month (partial unique index)."""
    __tablename__ = "kpi_snapshot"

    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[dict] = mapped_column(JSONB)
    kind: Mapped[str] = mapped_column(
        String(16), default="cumulative", server_default="cumulative")
    report_ref: Mapped[str | None] = mapped_column(String(512))

    __table_args__ = (
        CheckConstraint(
            "kind IN (" + ", ".join(f"'{k}'" for k in KPI_SNAPSHOT_KINDS)
            + ")", name="ck_kpi_snapshot_kind"),
        Index("uq_kpi_snapshot_monthly_period", "period_start", unique=True,
              postgresql_where=sqltext("kind = 'monthly'")),
    )


class KpiBaseline(PKMixin, Base):
    """The diagnostic BASELINE a KPI is judged against (pilot contract:
    time-to-quote halved vs the pre-pilot diagnostic). INSERT-only —
    setting a new value supersedes by INSERT (price-rule pattern), the
    newest row per metric is current, and every row carries its actor:
    the table IS the audit trail of who set which baseline when."""
    __tablename__ = "kpi_baseline"

    metric: Mapped[str] = mapped_column(String(64), index=True)
    value: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    measured_on: Mapped[date] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(255))

    __table_args__ = (
        CheckConstraint("value > 0", name="ck_kpi_baseline_value"),
    )


SHADOW_SENT_PRECISIONS = ("minute", "day")


class ShadowQuoteLine(PKMixin, Base):
    """Shadow operation (pilot weeks 2-3): one line of a quote the staff
    ACTUALLY sent with their old process, imported for comparison with
    the system's draft (app/shadow.py). INSERT-only: a corrected export
    is a new import (import_run); identical lines of overlapping exports
    count once in the report. The reference columns are stored as the
    file gave them — resolution to an inquiry happens at report time,
    so an unmatched reference stays visible instead of being guessed.
    Migration b4e6f8a0c2d3.

    customer_ref can be the customer's e-mail address or name: the
    redaction job (its sole other writer) blanks it past the retention
    window and on an Art.-17 purge, puts the inquiry id it resolved to
    into inquiry_ref (the report keeps pairing the line) and stamps
    redacted_at (migration 6e3b9d8f2a04)."""
    __tablename__ = "shadow_quote_line"

    import_run: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True),
                                                  index=True)
    source_filename: Mapped[str] = mapped_column(String(255))
    source_sha256: Mapped[str] = mapped_column(String(64), index=True)
    row_no: Mapped[int] = mapped_column(Integer)
    inquiry_ref: Mapped[str | None] = mapped_column(String(255))
    customer_ref: Mapped[str | None] = mapped_column(String(255))
    inquiry_date: Mapped[date | None] = mapped_column(Date)
    article_no: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 4))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # 'day' = the file gave a date only: time-to-quote then counts in
    # whole days, never a fabricated clock time
    sent_at_precision: Mapped[str] = mapped_column(String(8))
    redacted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "sent_at_precision IN ("
            + ", ".join(f"'{p}'" for p in SHADOW_SENT_PRECISIONS) + ")",
            name="ck_shadow_quote_line_precision"),
        CheckConstraint("quantity > 0", name="ck_shadow_quote_line_qty"),
        CheckConstraint("unit_price >= 0",
                        name="ck_shadow_quote_line_price"),
    )



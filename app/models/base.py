"""Supplier OS — entity map, migration #001 territory.

Design decisions encoded here (see Session 1 notes):
  D1: InboundMessage ≠ Inquiry. An inquiry is a folder; messages accumulate.
  D2: Position specs/confidence are JSONB, governed by field_requirement rows.
  D3: MatchCandidate stores its reasoning at creation time, immutably.
  D4: Correction is one generic append-only table.
  +   CatalogProduct (pinned to import batches), Clarification, and the
      eval/observability cluster (prompt_version, llm_call, golden_case,
      eval_run) — the three entities the brief omitted.

Deliberately absent in migration #001:
  - Contact persons (flat sender_email on Inquiry for V1 — decision pending)
  - embedding vector column on catalog_product (arrives in migration #002
    together with the matcher, M4 — no dead columns before their consumer)
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# Canonical status vocabularies, enforced at the DATABASE level via CHECK
# constraints — so even a raw-SQL bug cannot invent a state. The inquiry
# list must stay in sync with state_machine.S; a unit test asserts it.
INQUIRY_STATUSES = (
    "received", "parsing", "extracting", "gap_check",
    "awaiting_clarification", "matching", "pricing", "in_review",
    "approved", "sent", "won", "lost", "rejected",
)
QUOTE_STATUSES = ("draft", "approved", "sent", "won", "lost", "expired")
# One-click loss reasons (brief M7), required when a quote is marked lost
# (migration 1b20e1d792f1). 'keine_antwort' is only ever SUGGESTED by the
# system for a dead chain — a human confirms it.
LOSS_REASONS = ("preis", "lieferzeit", "spezifikation", "wettbewerber",
                "keine_antwort", "sonstiges")
# "sending" claims the row BEFORE the irreversible SMTP call, so an
# RQ retry after a failed commit cannot mail the customer twice
# (migration e6c1d84a2b53; same shape as FOLLOWUP_STATUSES).
CLARIFICATION_STATUSES = ("draft", "approved", "sending", "sent",
                          "answered", "expired", "superseded")
# "superseded": an unsent round whose wait ended before it went out
# (migration 904631b6167a) — terminal, never sent, not counted against
# the round cap (app.clarifications).
# "sending" claims the touch BEFORE the irreversible SMTP call: an RQ
# retry after a failed commit used to mail the customer a second copy.
# A row left in "sending" means one delivery attempt was made and its
# outcome is unknown — a human resolves it, the worker never retries it.
FOLLOWUP_STATUSES = ("scheduled", "drafted", "approved", "sending", "sent",
                     "due", "done", "cancelled")
# Who a touch is for: 'customer' touches are human-approved template mails; 'reminder' (salesperson) and 'escalation'
# (Vertriebsleiter) are INTERNAL — an in-app item plus an optional staff
# mail, never the customer. Internal rows use due/done instead of the
# approval path; followups.EDGES pins the per-kind graph.
FOLLOWUP_KINDS = ("customer", "reminder", "escalation")


def _status_ck(values: tuple[str, ...], name: str) -> CheckConstraint:
    quoted = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"status IN ({quoted})", name=name)


class Base(DeclarativeBase):
    pass


class PKMixin:
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(),
        nullable=False,
    )


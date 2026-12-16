"""Customer, inquiry, clarification, quote, follow-up, and audit ORM models."""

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
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sqltext
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import (
    CLARIFICATION_STATUSES,
    FOLLOWUP_KINDS,
    FOLLOWUP_STATUSES,
    INQUIRY_STATUSES,
    LOSS_REASONS,
    QUOTE_STATUSES,
    Base,
    PKMixin,
    _status_ck,
    utcnow,
)

if TYPE_CHECKING:
    from app.models.catalog import MatchCandidate

# --------------------------------------------------------------------------
# Parties & intake
# --------------------------------------------------------------------------

class Customer(PKMixin, Base):
    """The wholesaler's customer (the inquiry sender), not our customer.
    Our customer owns the whole database — single-tenant."""
    __tablename__ = "customer"

    name: Mapped[str] = mapped_column(String(255))
    erp_customer_no: Mapped[str | None] = mapped_column(String(64))
    default_email_domain: Mapped[str | None] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)

    # the importer's natural key (scripts/import_customers.py upserts on
    # it); partial, so customers created without an ERP number coexist
    __table_args__ = (
        Index("uq_customer_erp_customer_no", "erp_customer_no",
              unique=True,
              postgresql_where=sqltext("erp_customer_no IS NOT NULL")),
    )


class CustomerContact(PKMixin, Base):
    """One known sender address -> its customer. Matched BEFORE any
    domain rule: the small Installateur writing from office.meier@gmx.at
    is identified by the exact address, never by the freemail domain.
    Stored lower-cased (CHECK) so the match is an index lookup."""
    __tablename__ = "customer_contact"

    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customer.id"), index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    name: Mapped[str | None] = mapped_column(String(255))

    __table_args__ = (
        CheckConstraint("email = lower(email)",
                        name="ck_customer_contact_email_lower"),
    )


class CustomerDomain(PKMixin, Base):
    """Company mail domains -> customer (a customer may own several).
    UNIQUE: one domain names one customer, so a domain match can never
    silently pick between two. Freemail domains are refused by the
    importer and ignored by the matcher (app.intake.FREEMAIL_DOMAINS)."""
    __tablename__ = "customer_domain"

    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customer.id"), index=True)
    domain: Mapped[str] = mapped_column(String(255), unique=True)

    __table_args__ = (
        CheckConstraint("domain = lower(domain)",
                        name="ck_customer_domain_lower"),
    )


class DiagnosticBatch(PKMixin, Base):
    """One Diagnose (the paid pre-pilot measurement): a prospect's
    redacted samples, run through the demo box, labeled, scored. The
    final report sets report_date and purge_after (= report + 30 days)
    and arms a one-shot purge at that moment; the weekly redaction job
    is the backstop. Either purges every inquiry of the batch and stamps
    purged_at. Migration c5f7a9b1d3e4."""
    __tablename__ = "diagnostic_batch"

    name: Mapped[str] = mapped_column(String(128), unique=True)
    report_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))
    purge_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))
    purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))


class Inquiry(PKMixin, Base):
    __tablename__ = "inquiry"

    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("customer.id")
    )
    status: Mapped[str] = mapped_column(String(32), default="received", index=True)
    sender_email: Mapped[str | None] = mapped_column(String(255), index=True)
    # de | en | other — deterministic stopword scoring at intake
    # (app.language); unsure text keeps 'de', the genesis event says so
    language: Mapped[str] = mapped_column(String(8), default="de")
    product_family: Mapped[str | None] = mapped_column(String(64))
    # "wie letztes Mal" — reference-to-history lives in one nullable column
    references_inquiry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inquiry.id")
    )
    # contract v4 (migration 99fe5233084c): {text, zusatz, strasse, plz,
    # ort, land, parsed, confidence, unsicher} — verbatim + deterministic
    # split; inquiry-level, so NOT a position spec
    delivery_address: Mapped[dict | None] = mapped_column(JSONB)
    # a prospect's sample run through the demo box for the Diagnose
    # (app/diagnostic.py): its mail only ever goes to the sink, and its
    # content is purged with the batch (migration c5f7a9b1d3e4)
    diagnostic_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("diagnostic_batch.id"), index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(),
        onupdate=utcnow,
    )

    __table_args__ = (_status_ck(INQUIRY_STATUSES, "ck_inquiry_status"),)

    customer: Mapped[Customer | None] = relationship()
    messages: Mapped[list["InboundMessage"]] = relationship(back_populates="inquiry")
    positions: Mapped[list["Position"]] = relationship(back_populates="inquiry")
    events: Mapped[list["InquiryEvent"]] = relationship(back_populates="inquiry")


# a staff member's reply to one of OUR internal notifications (follow-up
# reminder/escalation, magic link), or such a notification itself
# delivered back into the intake mailbox: recorded, never an inquiry
STAFF_REPLY_CHANNEL = "staff_reply"


class InboundMessage(PKMixin, Base):
    """One email/upload. Clarification replies are new rows on the same
    inquiry — threading headers are how replies find their way home.
    The one inquiry-less row kind is a staff reply (channel staff_reply,
    migration cb1ef001b9a2): recorded so nothing is dropped, never
    routed into a customer conversation."""
    __tablename__ = "inbound_message"

    inquiry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inquiry.id"), index=True)
    # email | capture (reviewer upload: phone note, WhatsApp screenshot)
    # | staff_reply (no inquiry)
    channel: Mapped[str] = mapped_column(String(16), default="email")
    sender_email: Mapped[str | None] = mapped_column(String(255))
    subject: Mapped[str | None] = mapped_column(String(998))
    body_text: Mapped[str | None] = mapped_column(Text)
    raw_uri: Mapped[str | None] = mapped_column(String(512))  # original .eml/file
    attachments: Mapped[list | None] = mapped_column(JSONB)   # [{name, uri, mime}]
    # unique => a twice-delivered email (webhook + polling overlap) can
    # never become two inquiries. Postgres allows multiple NULLs, so
    # uploads without a Message-ID are unaffected.
    message_id_header: Mapped[str | None] = mapped_column(
        String(998), unique=True, index=True
    )
    in_reply_to_header: Mapped[str | None] = mapped_column(String(998), index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # DSGVO retention hook: a scheduled job scrubs body_text/raw payloads
    # past the customer's retention window and stamps this column.
    redacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # staff_reply rows only: the inquiry the answered notification was
    # about (its tagged Message-ID carries it). A D3/D20 notice names the
    # customer, a reply quotes it — the Art.-17 purge scrubs these rows
    # too. Never inquiry_id: a staff reply is no customer message. No
    # foreign key: a second inbound_message -> inquiry key made every
    # implicit join between the two tables ambiguous; intake only
    # records an id whose inquiry exists.
    about_inquiry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), index=True)

    __table_args__ = (
        CheckConstraint(
            f"inquiry_id IS NOT NULL OR channel = '{STAFF_REPLY_CHANNEL}'",
            name="ck_inbound_message_inquiry_or_staff_reply"),
        CheckConstraint(
            f"about_inquiry_id IS NULL OR channel = '{STAFF_REPLY_CHANNEL}'",
            name="ck_inbound_message_about_only_staff_reply"),
    )

    inquiry: Mapped[Inquiry | None] = relationship(back_populates="messages")


class OutboundMessage(PKMixin, Base):
    """Mail WE send (clarifications now, quotes/follow-ups later).
    Its message_id_header is what makes reply-routing airtight: a
    customer's answer carries our ID in In-Reply-To. Migration #002."""
    __tablename__ = "outbound_message"

    inquiry_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("inquiry.id"), index=True)
    clarification_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("clarification.id")
    )
    recipient: Mapped[str] = mapped_column(String(255))
    subject: Mapped[str | None] = mapped_column(String(998))
    body_text: Mapped[str | None] = mapped_column(Text)
    message_id_header: Mapped[str] = mapped_column(
        String(998), unique=True, index=True
    )
    in_reply_to_header: Mapped[str | None] = mapped_column(String(998))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # DSGVO hook: bodies quote customer content; scrubbed past retention.
    redacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InquiryEvent(PKMixin, Base):
    """Every state transition, forever. This table IS the audit trail,
    the KPI source, and the compliance evidence."""
    __tablename__ = "inquiry_event"

    inquiry_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("inquiry.id"), index=True)
    from_state: Mapped[str | None] = mapped_column(String(32))
    to_state: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(255))  # "worker:extraction" | user email
    detail: Mapped[dict | None] = mapped_column(JSONB)

    inquiry: Mapped[Inquiry] = relationship(back_populates="events")


# what a reviewer note belongs to: the won/lost decision, a reviewer-
# requested clarification round, a rejection's reason
REVIEWER_NOTE_KINDS = ("outcome", "clarification", "reject")


class ReviewerNote(PKMixin, Base):
    """A reviewer's free text on a decision (optional outcome note,
    clarification-request note, reject reason). Free text can name
    people ("Herr Huber, Tel. ..."), and inquiry_event is append-only
    and outlives the DSGVO scrub — so the text lives HERE and the event
    carries only note_id (review find: notes in event detail survived
    both the retention scrub and the Art.-17 purge). INSERT-only; the
    redaction job is the sole writer of text=None + redacted_at.
    Migration 5d2a8c7e1f93."""
    __tablename__ = "reviewer_note"

    inquiry_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("inquiry.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    actor: Mapped[str] = mapped_column(String(255))
    text: Mapped[str | None] = mapped_column(Text)
    redacted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "kind IN (" + ", ".join(f"'{k}'" for k in REVIEWER_NOTE_KINDS)
            + ")", name="ck_reviewer_note_kind"),
    )


# --------------------------------------------------------------------------
# Positions, requirements, clarifications
# --------------------------------------------------------------------------

class Position(PKMixin, Base):
    __tablename__ = "position"

    inquiry_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("inquiry.id"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    unit: Mapped[str | None] = mapped_column(String(16))
    free_text: Mapped[str | None] = mapped_column(Text)  # verbatim source line(s)
    product_family: Mapped[str | None] = mapped_column(String(64))
    specs: Mapped[dict] = mapped_column(JSONB, default=dict)        # D2
    confidence: Mapped[dict] = mapped_column(JSONB, default=dict)   # field -> 0..1
    # field -> confidence (None = model gave none) for stated fields read
    # below settings.confidence_threshold: never a gap, never auto-chosen
    # on; a reviewer correction removes the entry (migration 99fe5233084c)
    uncertain: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=sqltext("'{}'::jsonb"))

    inquiry: Mapped[Inquiry] = relationship(back_populates="positions")
    match_candidates: Mapped[list["MatchCandidate"]] = relationship(
        back_populates="position"
    )

    __table_args__ = (UniqueConstraint("inquiry_id", "line_no"),)


class FieldRequirement(PKMixin, Base):
    """The required-fields matrix, stored as data so domain experts can
    maintain it without a migration or deploy."""
    __tablename__ = "field_requirement"

    product_family: Mapped[str] = mapped_column(String(64), index=True)
    field_name: Mapped[str] = mapped_column(String(64))
    label_de: Mapped[str] = mapped_column(String(128))  # word used in emails/UI
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    validation_rule: Mapped[dict | None] = mapped_column(JSONB)
    # e.g. {"type": "enum", "values": [6,10,16,25,40]}
    #      {"type": "lookup", "table": "material_synonyms"}
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (UniqueConstraint("product_family", "field_name"),)


class Clarification(PKMixin, Base):
    """First-class record of the money moment. One row per question round;
    partial answers close a round and open the next."""
    __tablename__ = "clarification"

    inquiry_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("inquiry.id"), index=True)
    round_no: Mapped[int] = mapped_column(Integer, default=1)
    missing_fields: Mapped[list] = mapped_column(JSONB)  # [{position_id, field}]
    draft_email: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    # draft -> approved -> sent -> answered | expired;
    # draft | approved -> superseded (the wait ended unsent)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reply_message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inbound_message.id")
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        _status_ck(CLARIFICATION_STATUSES, "ck_clarification_status"),
    )


class Quote(PKMixin, Base):
    """Revisions are new rows (version), never mutations — negotiation
    history feeds the M5 discount-anomaly alert later."""
    __tablename__ = "quote"

    inquiry_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("inquiry.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    # draft -> approved -> sent -> won | lost | expired
    total_net: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    pdf_uri: Mapped[str | None] = mapped_column(String(512))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    loss_reason: Mapped[str | None] = mapped_column(String(64))

    lines: Mapped[list["QuoteLine"]] = relationship(back_populates="quote")

    __table_args__ = (
        UniqueConstraint("inquiry_id", "version"),
        _status_ck(QUOTE_STATUSES, "ck_quote_status"),
        CheckConstraint(
            "loss_reason IS NULL OR loss_reason IN ("
            + ", ".join(f"'{r}'" for r in LOSS_REASONS) + ")",
            name="ck_quote_loss_reason"),
    )


class QuoteLine(PKMixin, Base):
    """Not in the brief's entity list either — but a quote without lines
    can't carry per-position prices. Freezes what was offered."""
    __tablename__ = "quote_line"

    quote_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("quote.id"), index=True)
    position_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("position.id"))
    product_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("catalog_product.id"))
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    discount_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=0)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    applied_rules: Mapped[dict | None] = mapped_column(JSONB)  # price transparency

    quote: Mapped[Quote] = relationship(back_populates="lines")


class FollowUp(PKMixin, Base):
    __tablename__ = "follow_up"

    quote_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("quote.id"), index=True)
    touch_no: Mapped[int] = mapped_column(Integer, default=1)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    draft_email: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="scheduled")
    # customer: scheduled -> drafted -> approved -> sending -> sent
    # internal: scheduled -> [sending ->] due -> done;  both: -> cancelled
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # holds "freigegeben: <reviewer email>" — 255 like correction.actor;
    # at 32 an ordinary real address overflowed while the short test
    # address fit, so the suite never saw it (migration c3a7f81b9e40)
    outcome: Mapped[str | None] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(
        String(16), default="customer", server_default="customer")
    # internal touches only: the staff address the notification went (or
    # was to go) to — recorded with the 'sending' claim, before SMTP
    recipient: Mapped[str | None] = mapped_column(String(255))

    __table_args__ = (
        _status_ck(FOLLOWUP_STATUSES, "ck_follow_up_status"),
        CheckConstraint(
            "kind IN (" + ", ".join(f"'{k}'" for k in FOLLOWUP_KINDS) + ")",
            name="ck_follow_up_kind"),
    )


# --------------------------------------------------------------------------
# Learning & measurement (the cluster the brief forgot)
# --------------------------------------------------------------------------

class Correction(PKMixin, Base):
    """D4: append-only. Simultaneously the accuracy report, the prompt
    backlog, and the golden-set feeder."""
    __tablename__ = "correction"

    inquiry_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("inquiry.id"), index=True)
    entity: Mapped[str] = mapped_column(String(32))   # position | match | quote_line...
    record_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    field: Mapped[str] = mapped_column(String(64), index=True)
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(255))
    stage: Mapped[str] = mapped_column(String(32))    # pipeline stage when corrected
    # DSGVO hook: old/new values can contain personal data; the retention
    # job blanks them past the window, keeping field/stage/counts intact
    # so accuracy statistics survive redaction.
    redacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # old == new at write time: the reviewer re-submitted the stored value
    # (a CONFIRMATION, not a correction). Recorded, never inferred later:
    # the scrub blanks both values, and None == None made every scrubbed
    # correction a confirmation in the KPIs. NULL = written before this
    # column (migration d861b706d303); the redaction job stamps it from
    # the values before blanking them.
    confirmed: Mapped[bool | None] = mapped_column(Boolean)


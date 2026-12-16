"""Public tender radar, award intelligence, procedure, LV, and evidence ORM models."""

import uuid
from datetime import datetime
from decimal import Decimal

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
)
from sqlalchemy import text as sqltext
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    Base,
    PKMixin,
    _status_ck,
)

# --------------------------------------------------------------------------
# Tender radar (M12 step T1, ratified 2026-08-01) — migration #004
# --------------------------------------------------------------------------

class TenderNotice(PKMixin, Base):
    """One PUBLICATION from a public-procurement source, stored immutably.

    A procedure emits several notices over its life (competition, changes,
    the award result) — each is its own row, unique per (source, notice
    id), grouped by procedure_id where the source provides one. The
    aggregated per-procedure entity with a workflow lifecycle arrives with
    the desk steps (T4+), not here: T1 is pure ingestion.

    Relevance is scored deterministically at ingest (app/tenders/
    relevance.py) with a creation-time reasons string — same philosophy as
    match reasoning. Nothing is dropped: irrelevant notices are stored
    with their score (measured: 59% of raw CPV hits are noise). Cross-
    source duplicates (a German notice arriving via TED AND the national
    feed) are FLAGGED via cross_source_duplicate_of, never suppressed —
    the intake-dedupe philosophy applied to tenders.
    """
    __tablename__ = "tender_notice"

    source: Mapped[str] = mapped_column(String(16))  # ted | doee | kerndaten
    source_notice_id: Mapped[str] = mapped_column(String(128))
    procedure_id: Mapped[str | None] = mapped_column(String(128), index=True)
    notice_type: Mapped[str | None] = mapped_column(String(32))
    # competition | result | change | planning | other (source vocab mapped)
    title: Mapped[str | None] = mapped_column(Text)
    buyer_name: Mapped[str | None] = mapped_column(String(512))
    buyer_country: Mapped[str | None] = mapped_column(String(2))
    buyer_main_activity: Mapped[str | None] = mapped_column(String(64))
    cpv_codes: Mapped[list] = mapped_column(JSONB, default=list)
    contract_nature: Mapped[str | None] = mapped_column(String(32))
    publication_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True)
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 'angebot' | 'teilnahme' (BT-1311: two-stage procedures publish only
    # the request-to-participate deadline) | NULL = kind unknown
    deadline_kind: Mapped[str | None] = mapped_column(String(16))
    framework: Mapped[bool | None] = mapped_column(Boolean)  # None = unknown
    estimated_value: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    currency: Mapped[str | None] = mapped_column(String(3))
    # DE: CELEX id (above-threshold) or de-vob/de-vol/de-uvgo (below);
    # AT awards: OSB/USB flag. None = source doesn't say.
    legal_basis: Mapped[str | None] = mapped_column(String(32))
    source_url: Mapped[str | None] = mapped_column(String(1024))
    relevance_score: Mapped[float] = mapped_column()
    relevance_reasons: Mapped[str] = mapped_column(Text)  # creation-time
    relevant: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    cross_source_duplicate_of: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tender_notice.id"))
    raw_ref: Mapped[str | None] = mapped_column(String(512))  # raw_store path
    eforms_ref: Mapped[str | None] = mapped_column(String(512))
    # archived full eForms XML (T4: the structured criteria layer) —
    # written by collect_links from the SAME fetch that reads BT-15 links

    __table_args__ = (
        UniqueConstraint("source", "source_notice_id",
                         name="uq_tender_notice_source_id"),
        CheckConstraint(
            "deadline_kind IS NULL OR deadline_kind IN "
            "('angebot', 'teilnahme')",
            name="ck_tender_notice_deadline_kind"),
    )


class TenderAward(PKMixin, Base):
    """Winner intelligence (M12 step T2) — one row per awarded contract/
    lot of a RELEVANT result notice, INSERT-only. Extracted from the same
    payloads the radar archives; irrelevant notices never get award rows
    (re-derivable from raw payloads if the filter changes).

    Expiry is three-tier and never guessed (ratified): contract_end with
    expiry_basis='explizit' comes from the source; 'berechnet' is
    start+duration, labeled as computed; everything else has NO end date
    and surfaces on the report's watch list by award age instead.
    winner_name is verbatim (possibly several, joined ' · ');
    winner_key is folded for grouping only — legal entities are never
    merged by similarity."""
    __tablename__ = "tender_award"

    notice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tender_notice.id"), index=True)
    source: Mapped[str] = mapped_column(String(16))
    buyer_name: Mapped[str | None] = mapped_column(String(512))
    title: Mapped[str | None] = mapped_column(Text)
    lot_id: Mapped[str | None] = mapped_column(String(64))
    winner_name: Mapped[str | None] = mapped_column(Text)
    winner_key: Mapped[str | None] = mapped_column(String(255), index=True)
    value: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    currency: Mapped[str | None] = mapped_column(String(3))
    award_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True)
    contract_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))
    contract_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True)
    duration_months: Mapped[int | None] = mapped_column(Integer)
    framework: Mapped[bool | None] = mapped_column(Boolean)
    expiry_basis: Mapped[str | None] = mapped_column(String(16))
    # BT-58/BT-57: renewal options beyond the base end (contract_end stays
    # the base term — the option is recorded, never folded into a date)
    renewal_note: Mapped[str | None] = mapped_column(Text)


class TenderDocument(PKMixin, Base):
    """A tender's document reference (M12 step T3). kind='link' rows are
    always stored for relevant competitions; kind='file' rows additionally
    hold a fetched payload in the raw store — auto-downloaded ONLY for
    unambiguous direct file links, or hand-ingested via the CLI (portal
    walls are a human's job; automated logins never happen). kind='none'
    marks a notice whose sources yielded no usable link — without the
    marker, zero-link notices would be re-scanned forever."""
    __tablename__ = "tender_document"

    notice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tender_notice.id"), index=True)
    kind: Mapped[str] = mapped_column(String(8))       # link | file | none
    url: Mapped[str | None] = mapped_column(String(1024))
    filename: Mapped[str | None] = mapped_column(String(255))
    content_type: Mapped[str | None] = mapped_column(String(128))
    local_path: Mapped[str | None] = mapped_column(String(512))
    fmt: Mapped[str | None] = mapped_column(String(16))
    # gaeb-xml | gaeb90 | onlv | other; None = not (yet) recognized
    fetched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))
    # terminal --ingest attempt (success, zero positions, unsupported
    # format) — the selection filter; NULL = not yet attempted
    ingested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint("kind IN ('link', 'file', 'none')",
                        name="ck_tender_document_kind"),
    )


class TenderPosition(PKMixin, Base):
    """One Leistungsverzeichnis position, parsed deterministically from a
    tender document. specs/harvest_reasons come from the SHARED
    normalization dictionaries (no LLM in T3 — ratified; an eval-gated
    extraction upgrade is its own measured decision later). match holds
    the top candidates from the SAME match_position() the quote pipeline
    uses, serialized with their creation-time reasoning, plus the catalog
    batch they were computed against (pinning transparency)."""
    __tablename__ = "tender_position"

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tender_document.id"), index=True)
    notice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tender_notice.id"), index=True)
    rn: Mapped[str | None] = mapped_column(String(64))  # LV position no.
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    unit: Mapped[str | None] = mapped_column(String(16))
    short_text: Mapped[str | None] = mapped_column(Text)
    long_text: Mapped[str | None] = mapped_column(Text)
    product_family: Mapped[str | None] = mapped_column(String(64))
    specs: Mapped[dict] = mapped_column(JSONB, default=dict)
    harvest_reasons: Mapped[str | None] = mapped_column(Text)
    match: Mapped[list] = mapped_column(JSONB, default=list)
    match_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("catalog_import_batch.id"))
    matched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))


# --------------------------------------------------------------------------
# Tender desk T4 (ratified 2026-08-06) — migration #008
# --------------------------------------------------------------------------

TENDER_PROCEDURE_STATUSES = (
    "discovered",    # grouped from notices, nothing assessed yet
    "screened",      # relevance + notice-level facts in place
    "docs_pending",  # documents expected but not yet ingested
    "assessed",      # criteria extracted + go/no-go verdict computed
    "expired",       # every deadline passed WITHOUT a bid decision —
                     # worker-set, reversible (Fristerstreckung), never
                     # a decision
    "decided_bid",   # HUMAN decision: pursue (T5/T6 take over)
    "decided_pass",  # HUMAN decision: do not pursue
    "package_draft",  # T6: assembly in progress (loops on re-assembly)
    "package_ready",  # T6: HUMAN signed off the manifest (zero gaps)
    "submitted",      # T6: HUMAN uploaded via platform + QES
    "closed",        # deadline passed / withdrawn / result published
)


class TenderProcedure(PKMixin, Base):
    """The per-procedure lifecycle entity (T4, deliberately deferred from
    T1). Groups the publications of ONE procurement procedure: notices
    join via procedure_id where the source provides it, else via the
    cross-source twin flag, else each notice founds its own procedure.

    Status moves ONLY through app/tenders/procedure.py:transition() —
    the inquiry state machine's discipline (row lock, event trail,
    validated edges) applied to tenders. decided_bid/decided_pass are
    HUMAN-ONLY edges: the engine computes a verdict, a person decides."""
    __tablename__ = "tender_procedure"

    procedure_key: Mapped[str] = mapped_column(String(160), unique=True)
    # source procedure_id when present, else "notice:<uuid>" of the
    # founding notice — deterministic, never regrouped retroactively
    title: Mapped[str | None] = mapped_column(Text)
    buyer_name: Mapped[str | None] = mapped_column(String(512))
    buyer_country: Mapped[str | None] = mapped_column(String(2))
    status: Mapped[str] = mapped_column(String(16), default="discovered")
    deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True)   # earliest notice deadline
    deadline_kind: Mapped[str | None] = mapped_column(String(16))
    # the LAST lot's deadline of the authoritative notice — expiry means
    # every door has closed, not the first one
    deadline_latest: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))
    # German note when a published date cannot be a deadline (Prüfsystem
    # validity end, 2099 placeholder) — the deadline then stays unknown
    deadline_anomaly: Mapped[str | None] = mapped_column(Text)
    verdict: Mapped[str | None] = mapped_column(String(16))
    # go | no-go | conditional | unknown  (engine output, NEVER a decision)
    verdict_reasons: Mapped[str | None] = mapped_column(Text)  # German,
    # creation-time, deterministic — matcher-reasoning philosophy
    assessed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))

    __table_args__ = (
        _status_ck(TENDER_PROCEDURE_STATUSES, "ck_tender_procedure_status"),
        CheckConstraint(
            "verdict IN ('go', 'no-go', 'conditional', 'unknown')",
            name="ck_tender_procedure_verdict"),
        CheckConstraint(
            "deadline_kind IS NULL OR deadline_kind IN "
            "('angebot', 'teilnahme')",
            name="ck_tender_procedure_deadline_kind"),
    )


class TenderEvent(PKMixin, Base):
    """Append-only trail of everything that happened to a procedure —
    NEVER UPDATE/DELETE (inquiry_event discipline). Actor convention:
    workers 'worker:<stage>', humans = email address."""
    __tablename__ = "tender_event"

    procedure_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tender_procedure.id"), index=True)
    actor: Mapped[str] = mapped_column(String(255))
    event: Mapped[str] = mapped_column(String(64))
    from_status: Mapped[str | None] = mapped_column(String(16))
    to_status: Mapped[str | None] = mapped_column(String(16))
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)


class TenderCriterion(PKMixin, Base):
    """One MUST-criterion of a procedure, extracted deterministically
    (eForms codes, prose headings) or by the eval-gated tender_extract
    LLM task. verbatim_quote is the source's own words — the extraction
    philosophy of the quote pipeline applied to criteria. Rows are
    INSERT-only; a re-extraction writes a NEW extraction_run and the
    latest run is authoritative (supersede-by-INSERT, price-rule
    style)."""
    __tablename__ = "tender_criterion"

    procedure_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tender_procedure.id"), index=True)
    notice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tender_notice.id"))
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tender_document.id"))
    extraction_run: Mapped[uuid.UUID] = mapped_column(index=True)
    family: Mapped[str] = mapped_column(String(24))
    # ausschluss | eignung-befugt | eignung-wirtschaftlich |
    # eignung-technisch | formal | produkt
    code: Mapped[str | None] = mapped_column(String(64))
    # eForms code (exg-*/selection-criterion) when structured, else None
    binds: Mapped[str] = mapped_column(String(8))   # bidder | product
    verbatim_quote: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)  # German label
    source_tier: Mapped[str] = mapped_column(String(16))
    # structured > notice-prose > document (evidence hierarchy)
    curable: Mapped[bool | None] = mapped_column(Boolean)
    # Nachforderung possible? None = not stated (per-tender, never a
    # hardcoded taxonomy — a Nachforderungsausschluss inverts it)
    extraction: Mapped[str] = mapped_column(String(16))
    # deterministic | llm
    confidence: Mapped[float | None] = mapped_column()  # llm only

    __table_args__ = (
        CheckConstraint(
            "family IN ('ausschluss', 'eignung-befugt', "
            "'eignung-wirtschaftlich', 'eignung-technisch', "
            "'formal', 'produkt', 'sonstig')", name="ck_tender_criterion_family"),
        CheckConstraint("binds IN ('bidder', 'product')",
                        name="ck_tender_criterion_binds"),
        CheckConstraint(
            "source_tier IN ('structured', 'notice-prose', 'document')",
            name="ck_tender_criterion_tier"),
        CheckConstraint("extraction IN ('deterministic', 'llm')",
                        name="ck_tender_criterion_extraction"),
    )


# --------------------------------------------------------------------------
# Evidence library (M12 step T5, ratified 2026-08-07) — migration #010
# --------------------------------------------------------------------------

EVIDENCE_KINDS = (
    "zertifikat",            # ISO 9001, DVGW-Schulung, ...
    "registrierung",         # HR-/Firmenbuchauszug, Gewerbe, PQ-Eintrag
    "versicherung",          # Betriebshaftpflicht mit Deckungssummen
    "referenz",              # delivered project, structured attributes
    "eigenerklaerung",       # producible declaration TEMPLATE (gated on
                             # a profile fact, minutes of lead time)
    "hersteller-zertifikat", # pass-through cert of a manufacturer
    "sonstig",
)


class EvidenceItem(PKMixin, Base):
    """One thing the company can prove (T5). ONE generic table — the
    correction-table lesson: kinds + JSONB attributes over a table per
    kind. Rows are INSERT-only: a renewal is a NEW row whose `replaces`
    points at the old one (supersede-by-INSERT, price-rule style;
    current = unreplaced and unexpired). Files live in the gitignored
    evidence/ directory; only metadata enters the DB.

    referenz rows carry customer contact persons = personal data:
    contact_person has the redacted_at hook from day one (the future
    redaction job is its sole sanctioned writer, as everywhere)."""
    __tablename__ = "evidence_item"

    kind: Mapped[str] = mapped_column(String(24))
    title: Mapped[str] = mapped_column(String(255))
    issuer: Mapped[str | None] = mapped_column(String(255))
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict)
    # versicherung: {"deckung_eur": 3000000, "je": "schadensfall"}
    # referenz: {"families": [...], "dn_min":50, "dn_max":300, "pn":[16],
    #            "domain": "wasser", "year": 2023, "value_eur": 80000}
    # eigenerklaerung: {"profile_fact": "russia_declaration_clean",
    #                   "lead_days": 0}
    # hersteller-zertifikat: {"manufacturer": "ari", "cert": "DVGW",
    #                         "families": [...]}
    valid_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True)
    issued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))   # freshness demands compare against this
    file_path: Mapped[str | None] = mapped_column(String(512))
    contact_person: Mapped[str | None] = mapped_column(String(255))
    redacted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)
    replaces: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("evidence_item.id"))

    __table_args__ = (
        CheckConstraint(
            "kind IN ('zertifikat', 'registrierung', 'versicherung', "
            "'referenz', 'eigenerklaerung', 'hersteller-zertifikat', "
            "'sonstig')", name="ck_evidence_item_kind"),
        # a renewal FORK (two rows replacing the same old row) would
        # make 'current' ambiguous — partial unique index forbids it
        Index("uq_evidence_item_replaces", "replaces", unique=True,
              postgresql_where=sqltext("replaces IS NOT NULL")),
    )


class CriterionEvidence(PKMixin, Base):
    """One criterion's evidence verdict in one match run (T5) —
    INSERT-only, generational via match_run (the criterion-row pattern).
    reasons is German and written at creation time; the matcher is
    DETERMINISTIC (founder mandate 2026-08-07: reliable and consistent —
    identical inputs produce identical rows, pinned by test). status
    'gedeckt' is the forbidden-error surface: it must never be wrong."""
    __tablename__ = "criterion_evidence"

    procedure_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tender_procedure.id"), index=True)
    criterion_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tender_criterion.id"), index=True)
    evidence_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("evidence_item.id"))
    match_run: Mapped[uuid.UUID] = mapped_column(index=True)
    status: Mapped[str] = mapped_column(String(16))
    reasons: Mapped[str] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(
            "status IN ('gedeckt', 'beschaffbar', 'fehlt', 'unklar')",
            name="ck_criterion_evidence_status"),
    )

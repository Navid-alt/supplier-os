"""Pydantic v2 response schemas for core API endpoints.

Provides typed OpenAPI contracts for the main read endpoints while inheriting
``extra="allow"`` across all nested models so additive fields are never
silently stripped during serialization.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _FlexibleModel(BaseModel):
    """Base for API response contracts: allows additive keys and aliases."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


# ----------------------------------------------------------------- health / auth

class HealthResponse(_FlexibleModel):
    status: str


class ReadinessResponse(_FlexibleModel):
    status: str
    checks: dict[str, str] = Field(default_factory=dict)
    workers_alive: int | None = None
    failed_jobs: dict[str, int] | None = None
    failed_total: int | None = None


class WhoAmIResponse(_FlexibleModel):
    email: str | None = None


class StatusAckResponse(_FlexibleModel):
    status: str


# ----------------------------------------------------------------- inquiries

class InquiryBadges(_FlexibleModel):
    duplicate_suspect: bool
    alerts: int
    unpriced: int
    stale_messages: bool
    reply_after_send: bool
    followup_due: bool = False
    escalation: bool = False
    outcome_missing: bool = False


class InquiryListItem(_FlexibleModel):
    id: str
    status: str
    sender_email: str | None = None
    subject: str | None = None
    product_family: str | None = None
    created_at: str
    badges: InquiryBadges
    quote_total: float | None = None
    intake: dict[str, Any] = Field(default_factory=dict)


# ----------------------------------------------------------------- review bundle

class ReviewInquirySummary(_FlexibleModel):
    id: str
    status: str
    sender_email: str | None = None
    product_family: str | None = None
    created_at: str
    delivery_address: dict[str, Any] | None = None


class ReviewQuoteSummary(_FlexibleModel):
    id: str
    version: int
    status: str
    total_net: float | None = None
    sent_at: str | None = None
    loss_reason: str | None = None


class ReviewEventItem(_FlexibleModel):
    from_state: str | None = Field(default=None, alias="from")
    to: str
    actor: str
    at: str
    detail: dict[str, Any] | None = None


class ReviewCorrectionItem(_FlexibleModel):
    entity: str
    field: str
    old: str | None = None
    new: str | None = None
    confirmed: bool
    actor: str
    at: str


class ReviewFollowupItem(_FlexibleModel):
    id: str
    touch_no: int
    kind: str
    recipient: str | None = None
    due_at: str
    status: str
    draft: str | None = None
    outcome: str | None = None
    sent_at: str | None = None


class ReviewPositionItem(_FlexibleModel):
    id: str
    line_no: int
    quantity: float | None = None
    unit: str | None = None
    family: str | None = None
    free_text: str | None = None
    specs: dict[str, Any] | None = None
    spec_text: dict[str, str] = Field(default_factory=dict)
    confidence: dict[str, Any] | None = None
    uncertain: dict[str, Any] = Field(default_factory=dict)
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    line: dict[str, Any] | None = None
    pricing_alerts: list[dict[str, Any]] = Field(default_factory=list)


class ReviewBundleResponse(_FlexibleModel):
    inquiry: ReviewInquirySummary
    messages: list[dict[str, Any]] = Field(default_factory=list)
    positions: list[ReviewPositionItem] = Field(default_factory=list)
    quote: ReviewQuoteSummary | None = None
    clarifications: list[dict[str, Any]] = Field(default_factory=list)
    events: list[ReviewEventItem] = Field(default_factory=list)
    corrections: list[ReviewCorrectionItem] = Field(default_factory=list)
    followups: list[ReviewFollowupItem] = Field(default_factory=list)
    stale_messages: int
    unclassified_replies: int
    revision_notes: list[str] = Field(default_factory=list)
    gaps: dict[str, Any] = Field(default_factory=dict)
    parked: dict[str, Any] | None = None
    clarification_options: dict[str, Any] = Field(default_factory=dict)


# ----------------------------------------------------------------- KPIs

class KpiPeriodInfo(_FlexibleModel):
    key: str
    label: str
    start: str | None = None
    end: str | None = None


class KpiMetricValues(_FlexibleModel):
    inquiries_received: int
    drafts_created: int
    acceptance_no_touch_pct: float | None = None
    time_to_quote_hours_median: float | None = None
    time_to_quote_vs_baseline_pct: float | None = None
    quotes_sent: int
    win_rate_pct: float | None = None
    sent_value_eur: float | None = None
    won_value_eur: float | None = None
    followup_coverage_pct: float | None = None
    touch_rate_pct: float | None = None
    auto_match_rate_pct: float | None = None
    clarification_rate_pct: float | None = None
    clarification_loop_hours_median: float | None = None
    corrections_total: int
    guardrail_alerts: int
    guardrail_catches: int
    eur_protected: float | None = None
    reply_proposal_agreement_pct: float | None = None


class KpiMetricsResponse(_FlexibleModel):
    period: KpiPeriodInfo
    metrics: KpiMetricValues
    details: dict[str, Any] = Field(default_factory=dict)
    definitions: dict[str, str] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)
    targets: dict[str, Any] = Field(default_factory=dict)
    provisional: list[str] = Field(default_factory=list)
    provisional_note: str
    available_periods: list[str] = Field(default_factory=list)
    computed_at: str


# ----------------------------------------------------------------- tenders

class TenderCriterionItem(_FlexibleModel):
    id: str
    family: str
    code: str | None = None
    binds: str | None = None
    source_tier: str | None = None
    extraction: str | None = None
    curable: bool | None = None
    confidence: float | None = None
    quote: str | None = None
    description: str | None = None


class TenderProcedureDetailResponse(_FlexibleModel):
    id: str
    title: str | None = None
    procedure_key: str
    buyer_name: str | None = None
    buyer_country: str | None = None
    status: str
    verdict: str | None = None
    verdict_reasons: str | None = None
    deadline: str | None = None
    deadline_latest: str | None = None
    deadline_kind: str | None = None
    deadline_anomaly: str | None = None
    days_left: int | None = None
    deadline_passed: bool = False
    all_deadlines_passed: bool = False
    verdict_stale: bool = False
    assessed_at: str | None = None
    reminders: list[dict[str, Any]] = Field(default_factory=list)
    criteria: list[TenderCriterionItem] = Field(default_factory=list)
    nachweis_check: dict[str, Any] | None = None

"""Pydantic v2 request schemas for the FastAPI review & tender API."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, field_validator


class LoginLinkRequest(BaseModel):
    # Empty or invalid addresses must still return 200 (anti-enumeration).
    email: str = ""

    @field_validator("email", mode="before")
    @classmethod
    def _coerce_email(cls, value: Any) -> str:
        return value if isinstance(value, str) else ""


class TenderDecisionRequest(BaseModel):
    decision: str | None = None
    note: str | None = None


class TenderAnswerRequest(BaseModel):
    frage: Any = None
    fakten: Any = None


class SenderPatchRequest(BaseModel):
    sender_email: str | None


class SpecEditRequest(BaseModel):
    field: str
    value: Any = None


class ChooseMatchRequest(BaseModel):
    candidate_id: uuid.UUID


class QuoteLineOverrideRequest(BaseModel):
    field: str
    value: Any


class OutcomeRequest(BaseModel):
    outcome: str
    loss_reason: str | None = None
    note: str | None = None


class ClarificationRequestBody(BaseModel):
    fields: Any = None
    questions: Any = None
    note: str | None = None


class RejectRequest(BaseModel):
    reason: str | None = None


class DraftEditRequest(BaseModel):
    draft: str


class KpiBaselineRequest(BaseModel):
    # Accepts German decimal commas ("36,5") and ISO date strings.
    value_hours: str | int | float | Decimal
    measured_on: str | date
    note: str | None = None

    @field_validator("value_hours", mode="before")
    @classmethod
    def _reject_bool_hours(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("value_hours muss eine Zahl sein")
        return value

    @field_validator("measured_on", mode="before")
    @classmethod
    def _reject_non_date_measured_on(cls, value: Any) -> Any:
        if not isinstance(value, (str, date)) or isinstance(value, datetime):
            raise ValueError("measured_on muss ein Datum JJJJ-MM-TT sein")
        return value

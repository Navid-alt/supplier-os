"""Extraction: parsed text in, schema-validated verbatim positions out.

The model is a READER, not a judge (ratified 2026-07-20):
  - specs values are verbatim substrings of the source ("V4A", "1/2 Zoll",
    "bis KW 34") — normalization owns all mapping, the model resolves
    nothing and corrects nothing (DN500 is extracted as DN500).
  - fields the customer didn't state are absent, never guessed.
  - per-field confidence is the model's honesty about READING, not about
    meaning; calibration measures whether it can be trusted.

Output that fails schema validation is a FAILED call — RQ retries it, then
it lands visibly in the failed registry. The model never gets to improvise
formats. The same extract() serves the eval runner and the pipeline
worker: what gets scored is exactly what runs.
"""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from app import prompt_packs
from app.config import settings
from app.llm import chat, gated
from app.models import PromptVersion
from app.prompt_packs import PROMPTS_DIR

SPEC_KEYS = ("dn", "pn", "werkstoff", "anschluss", "medium", "liefertermin")
# Contract v4 (ratified 2026-09-25): + per-position temperatur (optional,
# never asked for — the matcher's T-max check reads it) and an
# inquiry-level lieferadresse. The CONTRACT is versioned with the packs:
# a v1..v3 pack is still held to its own schema (a temperatur key from it
# is an unknown key, rejected as before), a v4+ pack to the new one.
# Extra keys stay rejected in both.
SPEC_KEYS_V4 = SPEC_KEYS + ("temperatur",)
CONTRACT_V4_FROM = 4
FAMILIES = ("absperrklappe", "kugelhahn")


class ExtractionInvalid(Exception):
    """Model output that does not validate — a failed call, by definition."""


class ExtractedPosition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ALLOWED_SPEC_KEYS: ClassVar[tuple] = SPEC_KEYS

    line_no: int = Field(ge=1)
    quantity: str | None = None          # verbatim, e.g. "6 Stk"
    product_family: str | None = None    # absperrklappe | kugelhahn | null
    source_text: str | None = None       # verbatim source line(s) -> free_text
    specs: dict[str, str] = Field(default_factory=dict)
    confidence: dict[str, float] = Field(default_factory=dict)

    @field_validator("specs")
    @classmethod
    def _known_spec_keys_only(cls, v):
        unknown = set(v) - set(cls.ALLOWED_SPEC_KEYS)
        if unknown:
            raise ValueError(f"unknown spec keys: {sorted(unknown)}")
        return v

    @field_validator("product_family")
    @classmethod
    def _known_family(cls, v):
        if v is not None and v not in FAMILIES:
            raise ValueError(f"unknown family: {v}")
        return v

    @field_validator("confidence")
    @classmethod
    def _confidence_range(cls, v):
        for key, value in v.items():
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"confidence out of range: {key}={value}")
        return v


class ExtractionResult(BaseModel):
    """Contract v1..v3."""
    model_config = ConfigDict(extra="forbid")

    references_previous: bool = False
    positions: list[ExtractedPosition] = Field(default_factory=list)

    @model_validator(mode="after")
    def _line_numbers_unique(self):
        # line_no is the position's identity (UniqueConstraint(inquiry_id,
        # line_no); a revision after a reviewer round updates positions
        # BY line_no). Two readings with one number crashed the first
        # pass on the constraint but silently merged on a revision: the
        # second overwrote the first and the customer's other line
        # vanished without a note. Invalid output = a failed call.
        seen, duplicates = set(), set()
        for position in self.positions:
            (duplicates if position.line_no in seen else seen).add(
                position.line_no)
        if duplicates:
            raise ValueError(
                f"duplicate line_no: {sorted(duplicates)}")
        return self


class ExtractedPositionV4(ExtractedPosition):
    ALLOWED_SPEC_KEYS: ClassVar[tuple] = SPEC_KEYS_V4


class ExtractedAddress(BaseModel):
    """Verbatim delivery address + reading confidence. Splitting it into
    street/PLZ/Ort/Land is normalization's job (parse_address), never
    the model's."""
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)


class ExtractionResultV4(ExtractionResult):
    """Contract v4: + temperatur spec, + inquiry-level lieferadresse."""
    positions: list[ExtractedPositionV4] = Field(default_factory=list)
    lieferadresse: ExtractedAddress | None = None


def result_model(version: int | None) -> type[ExtractionResult]:
    """The schema a pack version is held to."""
    if version is not None and version >= CONTRACT_V4_FROM:
        return ExtractionResultV4
    return ExtractionResult


def load_pack(model: str, version: int) -> str:
    return prompt_packs.load_pack("extract", model, version,
                                  prompts_dir=PROMPTS_DIR)


def sync_prompt_version(session: Session, model: str, version: int) -> PromptVersion:
    """The pack file is the source of truth (git-versioned); the DB row
    mirrors it so llm_call/eval_run rows stay linkable and auditable."""
    return prompt_packs.sync_prompt_version(
        session, "extract", model, version, prompts_dir=PROMPTS_DIR)


def _parse_output(text: str, version: int | None = None) -> ExtractionResult:
    return prompt_packs.parse_json_model(
        text, result_model(version), ExtractionInvalid)


def extract(
    session: Session,
    text: str,
    *,
    model: str | None = None,
    prompt_version: int | None = None,
    inquiry_id=None,
) -> ExtractionResult:
    """The one extraction path — eval runner and pipeline worker both call
    this. One LLM call, hard-gated by the schema."""
    model = model or settings.llm_model
    version = prompt_version or settings.extract_prompt_version
    pv = sync_prompt_version(session, model, version)
    response = chat(
        session, task="extract", inquiry_id=inquiry_id,
        prompt_version_id=pv.id, model=model,
        messages=[{"role": "system", "content": pv.template},
                  {"role": "user", "content": text}])
    return gated(session, response,
                 lambda answer: _parse_output(answer, version),
                 ExtractionInvalid)

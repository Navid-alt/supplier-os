"""tender_extract: criteria prose in, schema-validated MUST-criteria out
(T4d, ratified 2026-08-06 — the tender pipeline's extract call point).

The model is a READER of Vergabeunterlagen/Bekanntmachungstext, not a
judge (the quote pipeline's ratified philosophy):
  - every criterion carries a VERBATIM quote of the demanding sentence —
    enforced as a hard gate (whitespace-normalized substring check), a
    fabricated quote is a failed call
  - family/binds classify what the text SAYS; anything the text does
    not state is absent — Zuschlagskriterien (award criteria) are NOT
    Eignungskriterien and must not be extracted
  - curable only when the text itself speaks about Nachforderung;
    silence = null, never a default
  - confidence is honesty about READING, calibration-checked once
    labeled volume exists

Output failing schema or the verbatim gate = failed call (retried, then
visible in the failed registry). The same extract_criteria() serves the
eval runner and the pipeline: what gets scored is what runs.
"""

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app import prompt_packs
from app.config import settings
from app.llm import chat, gated
from app.models import PromptVersion
from app.prompt_packs import PROMPTS_DIR
from app.prompt_packs import fold_ws as _fold_ws

FAMILIES = ("ausschluss", "eignung-befugt", "eignung-wirtschaftlich",
            "eignung-technisch", "formal", "produkt", "sonstig")


class CriteriaInvalid(Exception):
    """Model output that does not validate — a failed call."""


class ExtractedCriterion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    family: str
    binds: str
    verbatim_quote: str = Field(min_length=5)
    summary: str | None = None       # kurze deutsche Paraphrase
    curable: bool | None = None      # NUR wenn der Text es sagt
    confidence: float = Field(ge=0.0, le=1.0)

    @field_validator("family")
    @classmethod
    def _known_family(cls, v):
        if v not in FAMILIES:
            raise ValueError(f"unknown family: {v}")
        return v

    @field_validator("binds")
    @classmethod
    def _known_binds(cls, v):
        if v not in ("bidder", "product"):
            raise ValueError(f"unknown binds: {v}")
        return v


class CriteriaExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    criteria: list[ExtractedCriterion] = Field(default_factory=list)


def load_pack(model: str, version: int) -> str:
    return prompt_packs.load_pack("tender_extract", model, version,
                                  prompts_dir=PROMPTS_DIR)


def sync_prompt_version(session: Session, model: str,
                        version: int) -> PromptVersion:
    return prompt_packs.sync_prompt_version(
        session, "tender_extract", model, version, prompts_dir=PROMPTS_DIR)


def _parse_output(text: str, source_text: str) -> CriteriaExtraction:
    result = prompt_packs.parse_json_model(
        text, CriteriaExtraction, CriteriaInvalid)
    folded_source = _fold_ws(source_text)
    for criterion in result.criteria:
        if _fold_ws(criterion.verbatim_quote) not in folded_source:
            raise CriteriaInvalid(
                f"quote not verbatim in source: "
                f"{criterion.verbatim_quote[:80]!r}")
    return result


def extract_criteria(session: Session, text: str, *,
                     model: str | None = None,
                     prompt_version: int | None = None
                     ) -> CriteriaExtraction:
    """The one tender-criteria extraction path — eval runner and
    pipeline both call this. One LLM call, hard-gated."""
    model = model or settings.llm_model
    version = prompt_version or settings.tender_extract_prompt_version
    pv = sync_prompt_version(session, model, version)
    response = chat(
        session, task="tender_extract", inquiry_id=None,
        prompt_version_id=pv.id, model=model,
        messages=[{"role": "system", "content": pv.template},
                  {"role": "user", "content": text}])
    return gated(session, response,
                 lambda answer: _parse_output(answer, text), CriteriaInvalid)

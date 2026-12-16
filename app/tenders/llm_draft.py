"""tender_draft: package context in, German Begleitschreiben (or a
free-text answer) out — the tender pipeline's SECOND and FINAL LLM call
point (T6d, ratified 2026-08-09).

The model WRITES, it never DECIDES and never INVENTS: every fact in the
draft must come from the handed context (procedure, package manifest,
profile); the rubric-as-code grader rejects invented numbers outright
(any digit sequence in the output must exist in the context — the
quote-draft precedent). Human approval before anything enters the
package; the draft lands as a FILE the reviewer edits, never as sent
output.

Threat note (reviewed): context fields carry UNTRUSTED notice text
(buyer titles). A hostile title could try to steer the draft — the
blast radius is bounded by construction: this call has no tools, its
output is schema-gated prose that lands as a draft file behind the
package_ready human gate, and the rubric flags fact inventions. The
residual risk (a weird sentence in a draft letter) is exactly what
the human edit pass exists for."""

import json

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app import prompt_packs
from app.config import settings
from app.llm import chat, gated
from app.models import PromptVersion
from app.prompt_packs import PROMPTS_DIR


class DraftInvalid(Exception):
    """Model output that does not validate — a failed call."""


class TenderDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    betreff: str = Field(min_length=5, max_length=200)
    text: str = Field(min_length=100)


def load_pack(model: str, version: int) -> str:
    return prompt_packs.load_pack("tender_draft", model, version,
                                  prompts_dir=PROMPTS_DIR)


def sync_prompt_version(session: Session, model: str,
                        version: int) -> PromptVersion:
    return prompt_packs.sync_prompt_version(
        session, "tender_draft", model, version, prompts_dir=PROMPTS_DIR)


def _parse_output(text: str) -> TenderDraft:
    return prompt_packs.parse_json_model(text, TenderDraft, DraftInvalid)


def draft_tender_text(session: Session, context: dict, *,
                      model: str | None = None,
                      prompt_version: int | None = None) -> TenderDraft:
    """The one tender-draft path — eval runner and package CLI both
    call this. context carries verfahren/auftraggeber/frist/anlagen/
    firma facts and optionally 'frage' (a buyer free-text question) —
    the prompt handles both modes."""
    model = model or settings.llm_model
    version = prompt_version or settings.tender_draft_prompt_version
    pv = sync_prompt_version(session, model, version)
    response = chat(
        session, task="tender_draft", inquiry_id=None,
        prompt_version_id=pv.id, model=model,
        messages=[{"role": "system", "content": pv.template},
                  {"role": "user", "content": json.dumps(
                      context, ensure_ascii=False, indent=1)}])
    return gated(session, response, _parse_output, DraftInvalid)

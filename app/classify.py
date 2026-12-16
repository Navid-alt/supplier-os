"""classify: a customer's reply to a SENT quote in, ONE schema-gated label
out — LLM call point #3 of the three the architecture names (extract /
draft / classify — the model never decides control flow).

The model is a READER that PROPOSES, never a judge that decides:
  - label is one of won | lost | question | negotiating | other, with an
    evidence_quote that must be VERBATIM in the text the model was shown
    (whitespace-folded, casefolded, whole words, not a trivial fragment)
    — a fabricated quote fails the call (tender_extract precedent)
  - the outcome is ALWAYS confirmed by a human: the worker writes a
    proposal event, the reviewer clicks. Nothing here moves an inquiry.
  - confidence below settings.classify_min_confidence reads 'unklar' —
    a single global conservative threshold until labeled volume exists
    (the extraction calibration rule)

Precedence when one reply says several things (pinned by golden cases,
spelled out in the prompt pack):
  1. an UNCONDITIONAL decision on THIS quote wins: won or lost. A partial
     order is won; "wir bestellen" next to a side question is won.
  2. negotiating — price/discount/terms pushback, including orders made
     CONDITIONAL on better conditions ("mit 5 % mehr bestellen wir")
  3. question — Rückfragen about the offer, including orders made
     CONDITIONAL on a technical/availability answer
  4. other — out-of-office, auto-replies, "wir prüfen und melden uns",
     postponements without a decision ("vorerst nicht"), unrelated mail

The model sees the reply WITHOUT the quoted history below it (our own
quote mail says "Angebot", "Rückmeldung", prices — noise that would
otherwise be classified). The same classify_reply() serves the eval
runner and the worker: what gets scored is what runs.
"""

import json
import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import prompt_packs
from app.config import settings
from app.llm import chat, gated
from app.models import LlmCall, PromptVersion
from app.prompt_packs import PROMPTS_DIR
from app.prompt_packs import fold_ws as _fold_ws
from app.prompt_packs import unfence as _unfence

LABELS = ("won", "lost", "question", "negotiating", "other")
# the labels that carry an OUTCOME proposal; the rest only inform
OUTCOME_LABELS = ("won", "lost")
UNKLAR = "unklar"

# quoted history below the customer's own words — cut at the first marker
_SEPARATOR_RE = re.compile(
    r"^-{2,}\s*(?:urspr(?:ü|ue)ngliche nachricht|original message|"
    r"weitergeleitete nachricht|forwarded message)\s*-{2,}\s*$", re.I)
_ON_WROTE_RE = re.compile(r"^(?:am|on)\b.*\b(?:schrieb|wrote)\b", re.I)
_HEADER_FROM_RE = re.compile(r"^(?:von|from)\s*:\s*\S", re.I)
_HEADER_NEXT_RE = re.compile(
    r"^(?:gesendet|sent|datum|date|an|to|betreff|subject)\s*:", re.I)


class ClassifyInvalid(Exception):
    """Model output that does not validate — a failed call."""


class ReplyClassification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_quote: str = Field(min_length=2)

    @field_validator("label")
    @classmethod
    def _known_label(cls, v):
        if v not in LABELS:
            raise ValueError(f"unknown label: {v}")
        return v


@dataclass(frozen=True)
class Classified:
    result: ReplyClassification
    llm_call_id: object
    prompt_key: str          # "classify/<model>/v<N>" — the scored pack


def strip_quoted_history(body: str | None) -> str:
    """The customer's own words: everything above the first quoted-
    history marker, '>' lines dropped. Falls back to the whole body
    when stripping leaves nothing (a reply written INSIDE the quote
    is still a reply)."""
    lines = (body or "").splitlines()
    kept = []
    for i, line in enumerate(lines):
        s = line.strip()
        if _SEPARATOR_RE.match(s) or _ON_WROTE_RE.match(s):
            break
        # Gmail wraps "Am ... schrieb" over two lines
        if (s.lower().startswith(("am ", "on ")) and i + 1 < len(lines)
                and re.search(r"\b(?:schrieb|wrote)\b", lines[i + 1], re.I)):
            break
        # Outlook header block: "Von:" only counts with a header after it
        if _HEADER_FROM_RE.match(s) and any(
                _HEADER_NEXT_RE.match(n.strip()) for n in lines[i + 1:i + 4]):
            break
        if s.startswith(">"):
            continue
        kept.append(line)
    text = "\n".join(kept).strip()
    return text or (body or "").strip()


def reply_input_text(subject: str | None, body: str | None,
                     attachment_names: list[str] | None = None) -> str:
    """The exact text the model sees — and the text the verbatim gate
    checks against. Subject and attachment names are part of the reply
    ("anbei Bestellung_4711.pdf" is evidence)."""
    parts = []
    if subject:
        parts.append(f"Betreff: {subject}")
    names = [n for n in (attachment_names or []) if n]
    if names:
        parts.append("Anhänge: " + ", ".join(names))
    header = "\n".join(parts)
    own = strip_quoted_history(body)
    return f"{header}\n\n{own}" if header else own


# a quote shorter than this (one word) is no evidence of anything: 'PO',
# 'wir', 'un' occur in almost every reply
MIN_EVIDENCE_WORDS = 2
MIN_EVIDENCE_CHARS = 4
_WORD_CHAR_RE = re.compile(r"\w")


def evidence_problem(quote: str, source_text: str) -> str | None:
    """Why `quote` is not verbatim evidence from `source_text`, or None.
    Compared after whitespace/case folding, as WHOLE words: a folded
    whitespace-only quote is '' (in every string), and a fragment inside
    a longer word ('po' in 'Positionen') used to pass as evidence of a
    decision the reply never states."""
    folded = _fold_ws(quote)
    if (len(folded.split()) < MIN_EVIDENCE_WORDS
            and sum(ch.isalnum() for ch in folded) < MIN_EVIDENCE_CHARS):
        return f"evidence too short to be evidence: {quote[:80]!r}"
    pattern = re.escape(folded)
    if _WORD_CHAR_RE.match(folded[0]):
        pattern = r"(?<!\w)" + pattern
    if _WORD_CHAR_RE.match(folded[-1]):
        pattern += r"(?!\w)"
    if re.search(pattern, _fold_ws(source_text)) is None:
        return f"evidence not verbatim in reply: {quote[:80]!r}"
    return None


def load_pack(model: str, version: int) -> str:
    return prompt_packs.load_pack("classify", model, version,
                                  prompts_dir=PROMPTS_DIR)


def sync_prompt_version(session: Session, model: str,
                        version: int) -> PromptVersion:
    """Pack file = source of truth; the DB row mirrors it so llm_call and
    eval_run rows stay linkable. Packs are immutable once recorded."""
    return prompt_packs.sync_prompt_version(
        session, "classify", model, version, prompts_dir=PROMPTS_DIR)


def parse_output(text: str, source_text: str) -> ReplyClassification:
    result = prompt_packs.parse_json_model(
        text, ReplyClassification, ClassifyInvalid)
    problem = evidence_problem(result.evidence_quote, source_text)
    if problem is not None:
        raise ClassifyInvalid(problem)
    return result


def classify_reply(session: Session, text: str, *, model: str | None = None,
                   prompt_version: int | None = None,
                   inquiry_id=None) -> Classified:
    """The one classification path — eval runner and worker both call
    this. One LLM call, hard-gated by schema + verbatim evidence."""
    model = model or settings.llm_model
    version = prompt_version or settings.classify_prompt_version
    pv = sync_prompt_version(session, model, version)
    response = chat(
        session, task="classify", inquiry_id=inquiry_id,
        prompt_version_id=pv.id, model=model,
        max_tokens=settings.classify_max_output_tokens,
        messages=[{"role": "system", "content": pv.template},
                  {"role": "user", "content": text}])
    # the transport succeeded but an unusable answer must not read
    # success=True in the llm_call registry (gated marks the row, which
    # is still uncommitted, created in this very transaction)
    result = gated(session, response,
                   lambda answer: parse_output(answer, text), ClassifyInvalid)
    return Classified(result, response.llm_call_id,
                      f"classify/{model}/v{version}")


def evidence_from_call(response_text: str | None) -> str | None:
    """The evidence quote read back from its llm_call row. The proposal
    EVENT never stores it: events are append-only and survive the DSGVO
    retention scrub, the customer's words must not. Once the scrub has
    blanked response_text, the quote is gone with it (None)."""
    if not response_text:
        return None
    try:
        data = json.loads(_unfence(response_text))
    except (ValueError, TypeError):
        return None
    quote = data.get("evidence_quote") if isinstance(data, dict) else None
    return str(quote) if quote else None


def reply_proposals(session: Session, inquiry_id) -> list[dict]:
    """Every recorded classification of this inquiry's replies, oldest
    first, with the quote resolved from the llm_call row."""
    from app.models import InquiryEvent

    out = []
    for event in session.execute(
            select(InquiryEvent).where(InquiryEvent.inquiry_id == inquiry_id)
            .order_by(InquiryEvent.created_at, InquiryEvent.id)).scalars():
        entry = (event.detail or {}).get("reply_classification")
        if not entry:
            continue
        call = None
        if entry.get("llm_call_id"):
            try:
                import uuid
                call = session.get(LlmCall, uuid.UUID(entry["llm_call_id"]))
            except ValueError:
                call = None
        out.append({**entry, "at": event.created_at.isoformat(),
                    "evidence_quote": evidence_from_call(
                        call.response_text if call else None),
                    "redacted": bool(call is not None and call.redacted_at)})
    return out


def proposal_for(result: ReplyClassification,
                 min_confidence: float | None = None) -> str | None:
    """What the reviewer is offered: an outcome ('won'/'lost') only for a
    confident decision label; 'unklar' below the threshold; None when the
    reply carries no outcome (question/negotiating/other)."""
    threshold = (settings.classify_min_confidence
                 if min_confidence is None else min_confidence)
    if result.confidence < threshold:
        return UNKLAR
    return result.label if result.label in OUTCOME_LABELS else None

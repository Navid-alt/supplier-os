"""Clarification drafting — LLM call #2 of the three the architecture
allows. Input: the gap engine's findings (deterministic). Output: a
clarification email in the customer's language (German by default,
English for an 'en' inquiry — app.customer_language), schema-gated. The draft is born in status "draft" and
goes nowhere without a human approval (the clarification sibling of the
quote gate, ratified 2026-07-21)."""

import json

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import prompt_packs
from app.customer_language import customer_language, unit_label
from app.gap_check import GapReport, field_label
from app.llm import chat, gated
from app.models import InboundMessage, Inquiry, Position, PromptVersion
from app.prompt_packs import PROMPTS_DIR
from app.quoting import fmt_qty

# English edition: the question labels an English draft is written
# from, per field. The matrix carries German labels only
# (field_requirement.label_de — domain-configured data); these are the
# fixed English trade terms for the same field names. A field without
# an English label keeps its German one: a German word in an English
# mail still asks the question, a raw key ('werkstoff') would not.
FIELD_LABELS_EN = {
    "quantity": "Quantity",
    "dn": "Nominal size (DN)",
    "pn": "Pressure rating (PN)",
    "werkstoff": "Material",
    "anschluss": "Connection type",
    "medium": "Medium",
    "liefertermin": "Delivery date",
    "temperatur": "Operating temperature",
    "product_family": "Product type",
}
UNKNOWN_FAMILY_QUESTION = {
    "de": "Produktart (z. B. Absperrklappe, Kugelhahn)",
    "en": "Product type (e.g. butterfly valve, ball valve)",
}
# the subject a draft replies to when the inquiry carries none
DEFAULT_SUBJECT = {"de": "Ihre Anfrage", "en": "Your inquiry"}


class DraftInvalid(Exception):
    pass


def question_label(matrix: dict, family, field: str,
                   lang: str = "de") -> str:
    """The label a question is asked with, in the customer's language
    (the eval builds its contexts through this too — what gets scored
    is what runs)."""
    if lang == "en" and field in FIELD_LABELS_EN:
        return FIELD_LABELS_EN[field]
    return field_label(matrix, family, field)


class DraftResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str
    body: str


def sync_draft_prompt(session: Session, model: str, version: int) -> PromptVersion:
    return prompt_packs.sync_prompt_version(
        session, "draft", model, version, prompts_dir=PROMPTS_DIR)


def _angaben(specs: dict, lang: str = "de") -> dict:
    """Specs as the draft model sees them. The temperature pair (contract
    v4) is rendered in German — a raw [null, 120] is not something the
    qualified draft pack has ever been shown; every other field passes
    through exactly as it was qualified."""
    from app.normalization import format_temperatur
    out = dict(specs or {})
    if "temperatur" in out:
        out["temperatur"] = format_temperatur(out["temperatur"], lang)
    return out


def build_context(session: Session, inquiry: Inquiry,
                  report: GapReport, matrix: dict) -> dict:
    message = session.execute(
        select(InboundMessage).where(InboundMessage.inquiry_id == inquiry.id)
        .order_by(InboundMessage.received_at)
    ).scalars().first()
    positions = session.execute(
        select(Position).where(Position.inquiry_id == inquiry.id)
        .order_by(Position.line_no)).scalars().all()
    lang = customer_language(inquiry)

    def label(family, field_name):
        # an article-identified line whose family is outside the matrix
        # (every ARI/KSB family the extraction enum lacks) is still asked
        # for its quantity: a lookup by family found nothing and the raw
        # key 'quantity' went into a German customer mail's context
        return question_label(matrix, family, field_name, lang)

    by_line = {p.line_no: p for p in positions}
    questions = []
    for gap in report.missing:
        fam = by_line[gap["line_no"]].product_family
        questions.append({
            "position": gap["line_no"], "art": "fehlend",
            "frage_nach": label(fam, gap["field"]),
        })
    for item in report.verify:
        fam = by_line[item["line_no"]].product_family
        questions.append({
            "position": item["line_no"], "art": "bestaetigen",
            "frage_nach": label(fam, item["field"]),
            "genannter_wert": str(item["value"]),
        })
    questions.extend(
        {
            "position": line_no, "art": "fehlend",
            "frage_nach": UNKNOWN_FAMILY_QUESTION[lang],
        }
        for line_no in report.unknown_family
    )

    # 'language' is the LAST key: every German context is the qualified
    # v1 shape plus this one key, and the demo's recorded answers are
    # keyed by the exact request text
    return {
        "original_betreff": ((message.subject if message else None)
                             or DEFAULT_SUBJECT[lang]),
        "positionen": [
            {"position": p.line_no, "familie": p.product_family,
             # fmt_qty, not the raw Numeric: Decimal("12.000") renders as
             # "12.000", which a German reader takes for twelve THOUSAND —
             # in a mail we ask the customer to confirm.
             "menge": (f"{fmt_qty(p.quantity)} {unit_label(p.unit, lang)}"
                       if p.quantity else None),
             "angaben": _angaben(p.specs, lang), "quelle": p.free_text}
            for p in positions
        ],
        "fragen": questions,
        "language": lang,
    }


def draft_from_context(session: Session, context: dict,
                       *, model: str | None = None,
                       prompt_version: int | None = None,
                       inquiry_id=None) -> DraftResult:
    """Context in, schema-gated draft out — shared by the pipeline worker
    and the eval runner, so what gets scored is what runs. The pack
    defaults to the configured (qualified) one."""
    from app.config import settings
    model = model or settings.llm_model
    if prompt_version is None:
        prompt_version = settings.draft_prompt_version
    pv = sync_draft_prompt(session, model, prompt_version)
    response = chat(
        session, task="draft", inquiry_id=inquiry_id,
        prompt_version_id=pv.id, model=model,
        messages=[{"role": "system", "content": pv.template},
                  {"role": "user",
                   "content": json.dumps(context, ensure_ascii=False)}])
    return gated(session, response, _parse_draft, DraftInvalid)


def _parse_draft(text: str) -> DraftResult:
    return prompt_packs.parse_json_model(text, DraftResult, DraftInvalid)


def draft_clarification(session: Session, inquiry: Inquiry,
                        report: GapReport, matrix: dict,
                        *, model: str | None = None,
                        prompt_version: int | None = None) -> DraftResult:
    context = build_context(session, inquiry, report, matrix)
    return draft_from_context(session, context, model=model,
                              prompt_version=prompt_version,
                              inquiry_id=inquiry.id)

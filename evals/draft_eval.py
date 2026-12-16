"""Draft quality is graded by RUBRIC-AS-CODE, never by an LLM judge
(decided 2026-07-21): deterministic checks a clarification email must
pass. Tone niceties beyond these are what human approval is for.

Per language — context['language'], 'de' when absent; the English
edition runs every case in BOTH languages over the same truth:
  asks_all      every question's label (as the context states it, in
                the mail's language) appears in the body; in English
                the trade designator in the label's parenthesis counts
                as well ('DN' for 'Nominal size (DN)')
  positions     every questioned position number is referenced
  no_prices     no price/discount talk (nothing is promised)
  greeting      opens like a letter, in the language
  closing       ends with the language's Grußformel — the mailer's
                signature follows it, nothing else does
  length        body <= 200 words (busy people)
  subject       non-empty, carries the language's reply prefix
                ('AW:' for German, 'Re:' for English)
"""

import re

from app.customer_language import CLOSINGS

FORBIDDEN = {
    "de": ("€", "eur ", "preis", "rabatt", "kostenlos"),
    "en": ("€", "eur ", "price", "discount", "free of charge", "cost"),
}
GREETINGS = {
    "de": ("sehr geehrte", "guten tag", "hallo"),
    "en": ("dear ", "hello", "good morning", "good afternoon", "good day",
           "hi "),
}
SUBJECT_PREFIX = {"de": "aw:", "en": "re:"}
# how a position is referenced: the German pattern is the v1 rubric's,
# unchanged; English mails say 'item 1' / 'line 1' / 'position no. 1'
POSITION_REF = {
    "de": r"\b(?:pos\.?(?:ition)?\s*){position}\b",
    "en": r"\b(?:(?:pos\.?(?:ition)?|item|line)\s*(?:no\.?\s*)?){position}\b",
}
CHECKS = ("asks_all", "positions", "no_prices", "greeting", "closing",
          "length", "subject")
CHECKS_PER_DRAFT = len(CHECKS)


def language_of(context: dict) -> str:
    lang = context.get("language") or "de"
    return lang if lang in FORBIDDEN else "de"


def _label_asked(label: str, low: str, lang: str) -> bool:
    head = label.lower().split(" (")[0]
    if head in low:
        return True
    if lang == "en":
        designator = re.search(r"\(([^)]+)\)", label)
        if designator and re.search(
                rf"\b{re.escape(designator.group(1).lower())}\b", low):
            return True
    return False


def rubric(subject: str, body: str, context: dict) -> dict:
    lang = language_of(context)
    low = body.lower()
    questions = context.get("fragen", [])
    labels_found = [q for q in questions
                    if _label_asked(q["frage_nach"], low, lang)]
    positions_found = [
        q for q in questions
        if re.search(POSITION_REF[lang].format(position=q["position"]), low)]
    tail = low.rstrip().rstrip(".,!")
    checks = {
        "asks_all": len(labels_found) == len(questions),
        "positions": len(positions_found) == len(questions),
        "no_prices": not any(t in low for t in FORBIDDEN[lang]),
        "greeting": any(g in low for g in GREETINGS[lang]),
        "closing": any(tail.endswith(c) for c in CLOSINGS[lang]),
        "length": len(body.split()) <= 200,
        "subject": bool(subject.strip()) and subject.strip().lower()
        .startswith(SUBJECT_PREFIX[lang]),
    }
    return {"checks": checks,
            "passed": sum(checks.values()), "total": len(checks)}


def aggregate_drafts(case_results: dict) -> dict:
    passed = sum(r["passed"] for r in case_results.values())
    total = sum(r["total"] for r in case_results.values())
    return {"cases": len(case_results), "checks_passed": passed,
            "checks_total": total,
            "overall": round(passed / total, 4) if total else None}

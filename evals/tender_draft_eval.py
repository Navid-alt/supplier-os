"""Rubric-as-code grader for tender_draft (T6d) — NEVER LLM-judged
(the clarification-draft precedent). Checks per case:

  bezug        the draft names the Verfahren (title fragment) or buyer
  anlagen      references the Anlagen/Nachweise when the context has
               them (and the Preisblatt when positions exist)
  keine_zahlen every digit sequence (len>=2) in the output exists in
               the context — invented numbers are the deadliest
               failure of a legal-adjacent letter
  keine_preise no EUR amounts in the text (prices live in the
               Preisblatt only)
  laenge       Begleitschreiben 100-250 Wörter / Antwort 50-200
  form         greeting + Grußformel (letter mode); no LLM-meta talk
  frage        (question mode) answer contains a fakten fragment
"""

import json
import re

_NUMBER_RE = re.compile(r"\d[\d.,/]{1,}|\d")
_EUR_RE = re.compile(
    r"\d[\d.,]*\s*(?:eur|euro|€)|(?:eur|euro|€)\s*\d[\d.,]*", re.I)
_META_RE = re.compile(r"als ki|sprachmodell|ich kann nicht|as an ai",
                      re.I)


_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


def _canonical(number: str) -> str:
    """One numeric string, canonicalized: German thousands dots
    stripped, decimal comma -> dot, trailing separators dropped —
    '5.000' and '5000' become the same token. Date-like and dual
    notations keep their separators."""
    token = re.sub(r"[.,/]+$", "", number)
    if re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{2,4}", token) or \
            "/" in token:
        return token
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", token):
        token = token.replace(".", "")
    return token.replace(",", ".")


_MONTHS_DE = {"januar": 1, "jänner": 1, "jaenner": 1, "februar": 2,
              "märz": 3, "maerz": 3, "april": 4, "mai": 5, "juni": 6,
              "juli": 7, "august": 8, "september": 9, "oktober": 10,
              "november": 11, "dezember": 12}
_WORD_DATE_RE = re.compile(
    r"\b(\d{1,2})\.\s*(" + "|".join(_MONTHS_DE) + r")\s+(\d{4})\b", re.I)


def _fold_dates(text: str) -> str:
    """Every date becomes ONE token before tokenizing: ISO '2026-11-30'
    and '30. November 2026' both read as '30.11.2026'. Split into pieces,
    the date's bare day and month entered the number set on their own."""
    text = _ISO_DATE_RE.sub(
        lambda m: f"{int(m.group(3))}.{int(m.group(2))}.{m.group(1)}",
        text or "")
    return _WORD_DATE_RE.sub(
        lambda m: f"{int(m.group(1))}."
                  f"{_MONTHS_DE[m.group(2).lower()]}.{m.group(3)}", text)


def _numbers(text: str) -> set[str]:
    return {_canonical(m) for m in _NUMBER_RE.findall(_fold_dates(text))}


def _context_numbers(context_json: str) -> set[str]:
    """Context numbers PLUS the German renderings of every ISO date —
    '2026-09-15' legitimately appears as '15.09.2026' or '15.9.2026' in
    a letter; correct reformatting is not an invention. A date also
    allows its YEAR alone ('im September 2026') — but never its bare day
    or month: whitelisting those let an invented '30 Referenzen' ride on
    a Bindefrist of 2026-11-30 and '9 Wochen' on 2026-09-15."""
    numbers = _numbers(context_json)
    for year, month, day in _ISO_DATE_RE.findall(context_json):
        numbers.add(f"{day}.{month}.{year}")
        numbers.add(f"{int(day)}.{int(month)}.{year}")
        numbers.add(year)
    return numbers


def grade_draft_case(draft: dict, case: dict) -> dict:
    context = case["context"]
    is_question = bool(context.get("frage"))
    text = draft.get("text") or ""
    betreff = draft.get("betreff") or ""
    combined = f"{betreff} {text}"
    words = len(text.split())
    checks: dict = {}

    title = (context.get("verfahren") or "")
    buyer = (context.get("auftraggeber") or "")
    fragments = [f for f in (title[:25], buyer[:25]) if len(f) >= 8]
    checks["bezug"] = (any(f.lower() in combined.lower()
                           for f in fragments)
                       if fragments else True)

    if not is_question:
        anlagen = context.get("anlagen") or []
        checks["anlagen"] = ("nlagen" in text or "eigefügt" in text
                             or "eiliegend" in text) if anlagen else True
        checks["preisblatt_verweis"] = ("reisblatt" in text
                                        or "reisliste" in text) \
            if context.get("positionen") else True
        checks["laenge"] = 100 <= words <= 250
        checks["form"] = bool(re.search(
            r"sehr geehrte|guten tag", text, re.I)) and bool(re.search(
                r"freundlichen grüßen|freundliche grüße", text, re.I))
    else:
        checks["laenge"] = 50 <= words <= 200
        fakten = " ".join(str(f) for f in (context.get("fakten") or []))
        fact_words = [w for w in re.findall(r"\w{6,}", fakten)][:20]
        checks["frage_beantwortet"] = any(
            w.lower() in text.lower() for w in fact_words) \
            if fact_words else True

    context_numbers = _context_numbers(
        json.dumps(context, ensure_ascii=False))
    # EXACT match after canonicalization — the substring clause let any
    # digit-piece of a context number pass ('26 Wochen' rode on '2026',
    # review find). The betreff counts too: an invented number in the
    # subject line is as wrong as one in the body.
    invented = {n for n in _numbers(combined)
                if n not in context_numbers}
    checks["keine_zahlen_erfunden"] = not invented
    checks["keine_preise"] = not _EUR_RE.search(text)
    checks["kein_meta"] = not _META_RE.search(combined)

    return {"checks": checks,
            "passed": sum(checks.values()), "total": len(checks),
            "invented_numbers": sorted(invented)}


def aggregate_drafts(per_case: dict) -> dict:
    passed = sum(c["passed"] for c in per_case.values())
    total = sum(c["total"] for c in per_case.values())
    return {
        # the quote-draft aggregate shape — the runner's print/scores
        # branches key on these names
        "overall": round(passed / total, 4) if total else None,
        "checks_passed": passed, "checks_total": total,
        "cases": len(per_case),
    }

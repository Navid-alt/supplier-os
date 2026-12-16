"""Customer-facing language — single source of truth for DE/EN output.
inquiry.language, detected deterministically at intake (app.language), decides what the CUSTOMER
receives: 'en' = English clarification drafts, follow-up mails, quote
mail and quote PDF; 'de' and 'other' (a language we have no output for
— flag, never guess) = German. Internal staff mails (D3 reminder, D20
escalation, magic links) stay German whatever the customer wrote: they
never reach the customer.

Notation follows the language: de-AT '1.701,00' / '27.09.2026' — en-GB
'1,701.00' / '27 September 2026' (the month spelled out: a dd/mm vs
mm/dd guess has no place on a document the customer reads as binding).
"""

from decimal import ROUND_HALF_UP, Decimal

LANGUAGES = ("de", "en")
DEFAULT_LANGUAGE = "de"

# subject prefix of a reply, in the customer's mail-client convention
REPLY_PREFIX = {"de": "AW:", "en": "Re:"}

# closings a draft may end with, per language: the mailer strips them
# before appending the system signature (never a Grußformel twice), the
# reviewer's free-text block goes in before them. Longest first, so
# 'kind regards' never leaves a dangling 'kind'.
CLOSINGS = {
    "de": ("mit freundlichen grüßen", "mit freundlichen gruessen",
           "freundliche grüße", "freundliche gruesse", "beste grüße"),
    "en": ("with kind regards", "yours sincerely", "yours faithfully",
           "kind regards", "best regards", "sincerely", "regards"),
}

_CENT = Decimal("0.01")
_MONTHS_EN = ("January", "February", "March", "April", "May", "June",
              "July", "August", "September", "October", "November",
              "December")
# quantity units as extraction canonicalizes them (app.normalization);
# a unit without an English form passes through
_UNITS_EN = {"stk": "pcs", "paar": "pairs", "satz": "sets"}


def customer_language(inquiry) -> str:
    """'en' for an English inquiry, 'de' for everything else — German,
    unsure (kept 'de' at intake), 'other', or no language at all. Takes
    the inquiry or its language code."""
    code = (inquiry if isinstance(inquiry, str)
            else getattr(inquiry, "language", None))
    return "en" if (code or "").strip().lower() == "en" else DEFAULT_LANGUAGE


def all_closings() -> tuple:
    """Every known closing, both languages, longest first per language."""
    return tuple(c for lang in LANGUAGES for c in CLOSINGS[lang])


def fmt_money(value, lang: str = DEFAULT_LANGUAGE) -> str:
    """'8.712,00' (de) / '8,712.00' (en), cent rounding half-up."""
    if lang == "en":
        return format(Decimal(value).quantize(_CENT, ROUND_HALF_UP), ",.2f")
    from app.quoting import fmt_money_de
    return fmt_money_de(value)


def fmt_qty(quantity, lang: str = DEFAULT_LANGUAGE) -> str:
    """'2,5' (de) / '2.5' (en); scale zeros dropped either way."""
    from app.quoting import fmt_qty as plain
    from app.quoting import fmt_qty_de
    return plain(quantity) if lang == "en" else fmt_qty_de(quantity)


def fmt_pct(value, lang: str = DEFAULT_LANGUAGE) -> str:
    """'12,5' (de) / '12.5' (en)."""
    return fmt_qty(value, lang)


def fmt_date(day, lang: str = DEFAULT_LANGUAGE) -> str:
    """'27.09.2026' (de) / '27 September 2026' (en)."""
    if lang == "en":
        return f"{day.day} {_MONTHS_EN[day.month - 1]} {day.year}"
    return day.strftime("%d.%m.%Y")


def unit_label(unit, lang: str = DEFAULT_LANGUAGE) -> str:
    """The quantity unit as the customer reads it: 'Stk' -> 'pcs' on an
    English document. German output is exactly what it always was."""
    if lang != "en":
        return unit or "Stk"
    unit = (unit or "Stk").strip() or "Stk"
    return _UNITS_EN.get(unit.lower().rstrip("."), unit)

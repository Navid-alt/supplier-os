"""Deterministic language detection at intake — no LLM, no library.

Stopword scoring: every token is looked up in small per-language sets
(function words plus the trade phrases that open and close inquiries);
the language with the most hits wins when the evidence is clear. Words
two languages share ('in', 'an', 'am', 'was', 'will', 'also', 'war',
'so', 'man', 'des', 'du', 'den', 'pro', 'non', 'van', 'kind') are in
NO set or only one — a vote they cast would be noise.

Honesty over coverage (flag-never-guess):
  - de | en | other is all the pipeline needs: drafts are German-only
    (no English prompt pack), so the one actionable fact is "this
    customer did not write German".
  - 'other' needs POSITIVE evidence from one of the neighbour languages
    (it, fr, nl, pl, cs, hu). A German position list ("Kugelhahn DN50
    PN16 Messing IG") has almost no stopwords — low density alone must
    never read as 'foreign'.
  - Too little or too mixed evidence keeps 'de' and says sure=False.
"""

import re
from dataclasses import dataclass

MIN_HITS = 4          # below this the text is too short to judge
DOMINANCE = 2.0       # winner needs 2x the runner-up's hits

_STOPWORDS = {
    "de": {
        "der", "die", "das", "und", "ist", "nicht", "mit", "für", "fuer",
        "von", "zu", "den", "dem", "des", "ein", "eine", "einen", "einem",
        "einer", "auf", "wir", "sie", "ich", "uns", "ihr", "ihre", "ihnen",
        "bitte", "danke", "sehr", "geehrte", "geehrter", "damen", "herren",
        "freundlichen", "grüßen", "gruessen", "grüße", "gruesse", "gerne",
        "benötigen", "benoetigen", "brauchen", "angebot", "anfrage",
        "stück", "stueck", "stk", "oder", "wie", "aber", "noch", "nach",
        "bei", "bis", "über", "ueber", "unter", "lieferung", "können",
        "koennen", "würden", "wuerden", "möchten", "moechten", "hallo",
        "guten", "tag", "vielen", "dank", "liebe", "mfg", "lg", "anbei",
        "folgende", "folgendes", "sowie", "wäre", "waere", "hätten",
        "haetten", "zur", "zum", "im", "vom", "dass", "daß", "es", "sind",
        "haben", "wird", "werden", "bzw", "zzgl", "inkl", "unsere",
        "unser", "diese", "dieser", "folgenden", "benötigt", "stückzahl",
    },
    "en": {
        "the", "and", "is", "are", "for", "with", "of", "to", "from", "on",
        "at", "by", "we", "you", "your", "our", "please", "thank", "thanks",
        "regards", "best", "dear", "sir", "madam", "would", "could",
        "should", "need", "needs", "quote", "quotation", "offer", "request",
        "inquiry", "enquiry", "pieces", "pcs", "qty", "quantity", "delivery",
        "price", "prices", "this", "that", "these", "those", "have", "has",
        "be", "been", "not", "can", "us", "it", "its", "if", "or", "any",
        "all", "find", "attached", "below", "following", "hello", "hi",
        "looking", "forward", "send", "provide", "kindly", "there", "which",
        "what", "when", "sincerely", "yours",
    },
    # neighbour languages: positive evidence for 'other', nothing more
    "it": {"il", "lo", "gli", "di", "del", "della", "che", "con", "sono",
           "grazie", "cordiali", "saluti", "gentile", "offerta",
           "richiesta", "pezzi", "una", "uno", "questo", "questa",
           "nostro", "vostro", "anche", "buongiorno"},
    "fr": {"le", "la", "les", "et", "est", "pour", "avec",
           "nous", "vous", "votre", "merci", "bonjour", "cordialement",
           "madame", "monsieur", "offre", "demande", "pièces", "une",
           "dans", "sur", "pas", "que", "qui"},
    "nl": {"het", "een", "voor", "niet", "wij", "ons", "graag",
           "bedankt", "groeten", "offerte", "aanvraag", "stuks", "zijn",
           "worden", "alstublieft", "ook", "maar", "naar"},
    "pl": {"się", "nie", "jest", "dla", "oraz", "prosimy", "proszę",
           "dziękuję", "pozdrawiam", "zapytanie", "oferta", "sztuk", "szt",
           "jak", "są"},
    "cs": {"prosím", "děkuji", "dekuji", "pozdravem", "nabídka",
           "poptávka", "kusů", "jsou", "není", "dobrý"},
    "hu": {"és", "az", "egy", "hogy", "nem", "kérem", "köszönöm",
           "üdvözlettel", "ajánlat", "ajánlatkérés", "darab", "db"},
}

_TOKEN_RE = re.compile(r"[^\W\d_]+")
_PARAGRAPH_RE = re.compile(r"\n\s*\n")
# Corporate legal footers are the classic false vote: a three-line German
# inquiry above a twelve-line English confidentiality notice. Paragraphs
# carrying these markers are boilerplate, not the customer's language.
_BOILERPLATE_MARKERS = (
    "intended recipient", "confidential", "privileged", "disclaimer",
    "unauthorized", "unauthorised", "think before you print",
    "consider the environment", "registered office", "registered in",
    "company registration", "vertraulich", "irrtümlich", "irrtuemlich",
    "beabsichtigte empfänger", "firmenbuch", "handelsregister",
    "geschäftsführer", "geschaeftsfuehrer", "ust-id", "uid-nr",
)


def _content_text(text: str) -> str:
    return "\n\n".join(
        paragraph for paragraph in _PARAGRAPH_RE.split(text or "")
        if not any(marker in paragraph.lower()
                   for marker in _BOILERPLATE_MARKERS))

# What the reviewer needs to know at a glance: English inquiries get
# English customer output (drafts, follow-ups, quote mail and PDF —
# app.customer_language); every other language gets German, because
# no output in it is qualified (flag, never guess).
LANGUAGE_FLAGS = {
    "en": "Anfrage auf Englisch — Kundenausgabe auf Englisch",
    "other": "Anfrage nicht auf Deutsch — Kundenausgabe auf Deutsch",
}


@dataclass(frozen=True)
class LanguageGuess:
    code: str             # de | en | other
    sure: bool
    detected: str | None  # the winning set (it, fr, ...) when sure
    hits: dict

    def as_detail(self) -> dict:
        detail = {"code": self.code, "sure": self.sure}
        if self.detected and self.detected != self.code:
            detail["detected"] = self.detected
        return detail

    @property
    def flag(self) -> str | None:
        return LANGUAGE_FLAGS.get(self.code) if self.sure else None


def detect_language(text: str | None) -> LanguageGuess:
    tokens = _TOKEN_RE.findall(_content_text(text).lower())
    hits = {lang: sum(1 for t in tokens if t in words)
            for lang, words in _STOPWORDS.items()}
    ranked = sorted(hits.items(), key=lambda kv: (-kv[1], kv[0]))
    (best, best_hits), (_, second_hits) = ranked[0], ranked[1]
    sure = best_hits >= MIN_HITS and best_hits >= DOMINANCE * second_hits
    if not sure:
        return LanguageGuess("de", False, None, hits)
    code = best if best in ("de", "en") else "other"
    return LanguageGuess(code, True, best, hits)

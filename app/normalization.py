"""Canonical forms for extracted field values — the shared vocabulary of the
eval grader and runtime validation. Written once, used by both: the grader
normalizes extraction AND ground truth through these functions before its
exact-match comparison, and `field_requirement.validation_rule` lookups
resolve against the same dictionaries.

Design rules (grading defaults ratified 2026-07-18):
  - Exact match after normalization, no partial credit. Wrong = wrong.
  - Prefer flagging over guessing: unqualified family terms ("Edelstahl",
    "Sphäroguss", "Gewinde") normalize to an AMBIGUOUS candidate set, never
    to a silently-picked member. Resolving ambiguity is the matcher's job
    (it has product-family and catalog context) or the clarification loop's.
  - Parsers are permissive, validators strict: "DN47" parses to 47; that 47
    is not in the standard series is for validation/gap-check to flag.
  - No cross-standard guessing: ANSI "Class 150" is recognized as a pressure
    statement but NOT converted to a PN (the mapping is inexact) — it stays
    unparsed and therefore flagged.
  - Dates take an explicit reference date (inquiry receipt) — no wall-clock
    reads, so grading is deterministic and reproducible.

Canonical forms (must equal what catalog_product.attributes stores):
  dn         int (mm), e.g. 50                      [inch/Zoll mapped]
  pn         int (bar), 2.5 as float                 [PN series]
  werkstoff  EN Werkstoffnummer string ("1.4408") for steels/stainless,
             DIN trade short form for cast irons ("GG25", "GGG40"),
             uppercase trade name for polymers/nonferrous ("PTFE", "CW617N")
  anschluss  one of: wafer | lug | flansch | IG | AG | schweiss
  quantity   (Decimal, unit) with unit in Stk | m | Paar | Satz
  date       (iso_start, iso_end) inclusive range, "sofort" -> (ref, ref)
  medium     lowercased text, common synonyms folded
  temperatur (min_c, max_c) °C pair, either end None when unstated
             ("bis 120 °C" -> (None, 120), "90 °C" -> (90, 90))
  lieferadresse  (strasse, plz, ort, land) folded key; storage keeps the
             verbatim text next to the parsed parts (parse_address)
"""

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from app.normalization_tables import (  # noqa: F401 — re-exported for callers
    _ANSCHLUSS_SYNONYMS,
    _ASAP,
    _COUNTRY_PREFIX,
    _COUNTRY_WORDS,
    _EIGHTHS_TO_DN,
    _MEDIUM_SYNONYMS,
    _MONTHS,
    _NUMBER_WORDS,
    _UNCONVERTED_UNITS,
    _UNIT_SYNONYMS,
    _WERKSTOFF_SYNONYMS,
    _WNR_ALIASES,
    ANSCHLUSS_PROSE_TOKENS,
    DN_SERIES,
    FAMILY_TERMS,
)

OK = "ok"
AMBIGUOUS = "ambiguous"
UNPARSED = "unparsed"


@dataclass(frozen=True)
class Norm:
    """Result of normalizing one field value.

    status "ok"        -> value holds the single canonical form
    status "ambiguous" -> candidates holds >1 canonical possibilities
    status "unparsed"  -> nothing recognized; the field must be flagged
    """
    raw: str
    status: str
    value: object = None
    candidates: tuple = field(default_factory=tuple)

    def key(self):
        """Hashable identity for exact-match grading. Candidate members are
        str-coerced so the key space matches the grader's list-form paths
        (which coerce with str()) — pn is the first field with non-string
        candidates, and int-vs-str keys must not split equal facts."""
        if self.status == OK:
            return (OK, self.value)
        if self.status == AMBIGUOUS:
            return (AMBIGUOUS, frozenset(str(c) for c in self.candidates))
        return (UNPARSED,)


def _ok(raw, value) -> Norm:
    return Norm(raw=raw, status=OK, value=value)


def _ambiguous(raw, candidates) -> Norm:
    return Norm(raw=raw, status=AMBIGUOUS, candidates=tuple(candidates))


def _unparsed(raw) -> Norm:
    return Norm(raw=raw, status=UNPARSED)


def _clean(text) -> str:
    return str(text).strip()


# --------------------------------------------------------------------------
# DN — Nennweite
# --------------------------------------------------------------------------

_DN_RE = re.compile(r"^(?:dn|nw|nennweite)?\s*(\d{1,4})(?:\s*mm)?$", re.I)
# whole+fraction ("1 1/2\""), fraction ("3/4 Zoll"), or whole ("2\"") —
# the inch marker is mandatory so a bare number stays a DN value.
_INCH_RE = re.compile(
    r'^(?:(\d+)\s+(\d+)\s*/\s*(\d+)|(\d+)\s*/\s*(\d+)|(\d+))'
    r'\s*(?:"|″|zoll|in\.?)$', re.I)


def normalize_dn(text) -> Norm:
    raw = _clean(text)
    m = _DN_RE.match(raw)
    if m:
        return _ok(raw, int(m.group(1)))
    m = _INCH_RE.match(raw)
    if m:
        whole = int(m.group(1) or m.group(6) or 0)
        num, den = m.group(2) or m.group(4), m.group(3) or m.group(5)
        eighths = whole * 8
        if num:
            num, den = int(num), int(den)
            if den == 0 or (num * 8) % den:
                return _unparsed(raw)
            eighths += num * 8 // den
        dn = _EIGHTHS_TO_DN.get(eighths)
        return _ok(raw, dn) if dn else _unparsed(raw)
    return _unparsed(raw)


# --------------------------------------------------------------------------
# PN — Druckstufe
# --------------------------------------------------------------------------

PN_SERIES = frozenset((2.5, 4, 6, 10, 16, 25, 40, 63, 100, 160, 250, 320, 400))

_PN_RE = re.compile(r"^(?:pn)?\s*(\d{1,3}(?:[.,]\d)?)(?:\s*bar)?$", re.I)
# dual rating ("PN10/16", "PN 25/40" — how dual-class valves are written
# in catalogs AND inquiries): both classes are satisfied -> candidate pair
_PN_DUAL_RE = re.compile(
    r"^(?:pn)?\s*(\d{1,3})\s*/\s*(?:pn)?\s*(\d{1,3})(?:\s*bar)?$", re.I)
_ANSI_RE = re.compile(r"^(?:ansi\s*)?class\s*\d+$|^\d+\s*lbs?$", re.I)


def normalize_pn(text) -> Norm:
    raw = _clean(text)
    if _ANSI_RE.match(raw):
        # Recognized but deliberately not converted: Class->PN is inexact.
        return _unparsed(raw)
    m = _PN_DUAL_RE.match(raw)
    if m:
        first, second = int(m.group(1)), int(m.group(2))
        if first == second:
            return _ok(raw, first)
        # Parser-generated candidate pairs must be valid by construction
        # like the curated dictionary sets: gap_check's enum VERIFY skips
        # candidate lists, so an off-series pair ("1/2" inch fraction,
        # ANSI "150/300") must stay unparsed-and-flagged, never become a
        # silently-stated pn. All real dual ratings are series pairs.
        if {first, second} <= PN_SERIES:
            return _ambiguous(raw, tuple(sorted((first, second))))
        return _unparsed(raw)
    m = _PN_RE.match(raw)
    if not m:
        return _unparsed(raw)
    num = float(m.group(1).replace(",", "."))
    return _ok(raw, int(num) if num.is_integer() else num)


# --------------------------------------------------------------------------
# Werkstoff
# --------------------------------------------------------------------------

# Werkstoffnummern whose canonical form is the DIN trade short name instead
_WNR_RE = re.compile(r"^([0-3])\s*[.,]\s*(\d{4})$")
_WNR_EMBEDDED_RE = re.compile(r"\b([0-3])[.,](\d{4})\b")
# designation spellings with internal whitespace, folded before clause scan
_ENJ_SPACE_RE = re.compile(r"\ben[- ]?j([lsmw])\s*[- ]\s*(\d{4})\b")
_GGG_SPACE_RE = re.compile(r"\bggg\s*[- ]\s*(\d{2}(?:[.,]\d)?)\b")
_GG_SPACE_RE = re.compile(r"\bgg\s*[- ]\s*(\d{2})\b")


def normalize_werkstoff(text) -> Norm:
    raw = _clean(text)
    m = _WNR_RE.match(raw)
    if m:
        wnr = f"{m.group(1)}.{m.group(2)}"
        return _ok(raw, _WNR_ALIASES.get(wnr, wnr))
    key = " ".join(raw.lower().replace("ß", "ss").split())
    # second try without spaces: "GGG 40" -> "ggg40"
    hit = _WERKSTOFF_SYNONYMS.get(key) or _WERKSTOFF_SYNONYMS.get(
        key.replace(" ", ""))
    if hit is not None:
        if len(hit) == 1:
            return _ok(raw, hit[0])
        return _ambiguous(raw, hit)
    # Werkstoffnummern embedded in prose — "Edelstahl 1.4408" is how
    # customers actually write it. One number -> that; several ("1.4404/
    # 1.4408") -> the ambiguous set. Deterministic, no guessing.
    embedded = _WNR_EMBEDDED_RE.findall(raw)
    wnrs = sorted({_WNR_ALIASES.get(w, w)
                   for w in (f"{a}.{b}" for a, b in embedded)})
    if len(wnrs) == 1:
        return _ok(raw, wnrs[0])
    if len(wnrs) > 1:
        return _ambiguous(raw, wnrs)
    # Trade names embedded in clauses (LV pattern: "Gehäuse aus Sphäroguss
    # EN-GJS-400-15, Scheibe Edelstahl"): scan for known dictionary terms
    # with word boundaries. A single SPECIFIC resolution (one-material
    # term like EN-GJS-400-15) outranks vague companions (Sphäroguss,
    # Edelstahl); several conflicting specifics or only-vague-and-mixed
    # stays flagged — never guessed. Catalogs write designations with
    # internal spaces ("EN-JS 1049", "GGG - 40.3") — fold those before the
    # scan. Each matched term is masked out so its substrings ("gjs-400"
    # inside "en-gjs-400-18-lt") cannot count as a second resolution.
    scan = _ENJ_SPACE_RE.sub(lambda m: f"en-j{m.group(1)}{m.group(2)}", key)
    scan = _GGG_SPACE_RE.sub(lambda m: f"ggg{m.group(1)}", scan)
    scan = _GG_SPACE_RE.sub(lambda m: f"gg{m.group(1)}", scan)
    resolutions = set()
    for term in sorted(_WERKSTOFF_SYNONYMS, key=len, reverse=True):
        # short terms are too collision-prone for prose scanning, with
        # two deliberate exceptions: "V4A"/"V2A" are unambiguous trade
        # tokens and common in LV position texts (real ASFINAG find)
        if len(term) < 4 and term not in ("v4a", "v2a"):
            continue
        pattern = rf"(?<![a-z0-9äöü]){re.escape(term)}(?![a-z0-9äöü])"
        if re.search(pattern, scan):
            resolutions.add(_WERKSTOFF_SYNONYMS[term])
            scan = re.sub(pattern, lambda m: " " * len(m.group(0)), scan)
    scalars = {r for r in resolutions if len(r) == 1}
    if len(scalars) == 1:
        return _ok(raw, next(iter(scalars))[0])
    if not scalars and len(resolutions) == 1:
        return _ambiguous(raw, next(iter(resolutions)))
    if not scalars and len(resolutions) > 1:
        # several vague terms ("Edelstahl V4A", "Sphäroguss Gusseisen"):
        # they AGREE when their candidate sets intersect — the
        # intersection is the honest narrowing; disjoint sets stay a
        # flagged conflict
        common = set.intersection(*(set(r) for r in resolutions))
        if common:
            return _ambiguous(raw, tuple(sorted(common)))
    return _unparsed(raw)


# --------------------------------------------------------------------------
# Anschluss
# --------------------------------------------------------------------------

def normalize_anschluss(text) -> Norm:
    raw = _clean(text)
    key = " ".join(raw.lower().replace("ß", "ss")
                   .replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
                   .split())
    hit = _ANSCHLUSS_SYNONYMS.get(key)
    if hit is None:
        return _unparsed(raw)
    if len(hit) == 1:
        return _ok(raw, hit[0])
    return _ambiguous(raw, hit)


# --------------------------------------------------------------------------
# Prose scans shared by catalog import and LV ingestion
# --------------------------------------------------------------------------

def fold_text(text: str | None) -> str:
    """Full German fold for prose scanning (ß->ss, umlauts->ae/oe/ue)."""
    return ((text or "").lower().replace("ß", "ss").replace("ä", "ae")
            .replace("ö", "oe").replace("ü", "ue"))


def anschluss_hits(text: str | None) -> set:
    """The raw consume-scan hit set — callers that must distinguish
    'no evidence' from 'ambiguous evidence' (the LV harvester: an
    ambiguous short text is a deliberate block the long text must not
    override) read the set; scan_anschluss keeps the single-value
    contract."""
    folded = fold_text(text)
    hits: set = set()
    for token, canon in ANSCHLUSS_PROSE_TOKENS:
        if token in folded:
            hits.update(canon)
            folded = folded.replace(token, " ")
    return hits


def scan_anschluss(text: str | None) -> str | None:
    hits = anschluss_hits(text)
    return next(iter(hits)) if len(hits) == 1 else None


def scan_family(text: str | None) -> str | None:
    # fold BOTH sides: LV prose and DATANORM short texts carry
    # transliterated spellings ("Rueckschlagklappe") that a bare
    # lower() against the umlaut keywords silently missed
    low = fold_text(text)
    for keyword, family in FAMILY_TERMS:
        if fold_text(keyword) in low:
            return family
    return None


# --------------------------------------------------------------------------
# Quantity
# --------------------------------------------------------------------------

def is_quantity_unit(token: str) -> bool:
    """A word that follows a quantity ('2 Stück', '100 VE'). Not the bare
    multiplier 'x' — '4711 234 567 x 5' names an article, then a count."""
    low = str(token).strip().casefold().rstrip(".")
    return low != "x" and (low in _UNIT_SYNONYMS
                           or low in _UNCONVERTED_UNITS)


_DOZEN = ("dutzend", "dozen")
_WORD_QTY_RE = re.compile(
    r"^(?:je\s+|ca\.?\s*)?([a-zäöüß]+)(?:\s*\((\d+)\))?"
    r"(?:\s+(dutzend|dozen))?(?:\s+([a-zäöü.]+))?$", re.I)
_BARE_DOZEN_RE = re.compile(r"^(?:ein\s+|a\s+)?(dutzend|dozen)"
                            r"(?:\s+([a-zäöü.]+))?$", re.I)

_QTY_RE = re.compile(
    r"^(?:je\s+|ca\.?\s*|x\s*)?(\d[\d.,]*)\s*([a-zäöü.]+)?$", re.I)
_QTY_TRAILING_X_RE = re.compile(r"^(\d[\d.,]*)\s*x$", re.I)


def _parse_number_de(s: str) -> Decimal:
    """German conventions: comma = decimal, dot = thousands separator when
    grouping by three ("1.000" -> 1000), otherwise decimal ("2.5")."""
    s = s.strip().rstrip(".,")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    return Decimal(s)


def _word_quantity(raw: str) -> Norm | None:
    """'zwei Stück' -> (2, Stk) · 'drei' -> (3, Stk) · 'ein Dutzend' ->
    (12, Stk) · 'zwei (2) Stück' -> (2, Stk). None when the text does not
    start with a number word. 'zwei (3) Stück' states two numbers and
    stays unparsed, as does 'ein paar' (one pair, or 'a few'?)."""
    m = _BARE_DOZEN_RE.match(raw)
    if m:
        word, number, unit_raw = None, Decimal(12), m.group(2)
    else:
        m = _WORD_QTY_RE.match(raw)
        if not m or m.group(1).casefold() not in _NUMBER_WORDS:
            return None
        word = m.group(1).casefold()
        number = Decimal(_NUMBER_WORDS[word])
        if m.group(2) is not None and Decimal(m.group(2)) != number:
            return _unparsed(raw)
        if m.group(3):
            number *= 12
        unit_raw = m.group(4)
    unit_raw = (unit_raw or "").strip().lower()
    if not unit_raw:
        return _ok(raw, (number, "Stk"))
    unit = (_UNIT_SYNONYMS.get(unit_raw)
            or _UNIT_SYNONYMS.get(unit_raw.rstrip(".")))
    if unit is None:
        return _unparsed(raw)
    if unit == "Paar" and _NUMBER_WORDS.get(word) == 1:
        return _unparsed(raw)
    return _ok(raw, (number, unit))


def normalize_quantity(text) -> Norm:
    raw = _clean(text)
    m = _QTY_TRAILING_X_RE.match(raw) or _QTY_RE.match(raw)
    if not m:
        return _word_quantity(raw) or _unparsed(raw)
    try:
        number = _parse_number_de(m.group(1))
    except InvalidOperation:
        return _unparsed(raw)
    unit_raw = (m.group(2) or "").strip().lower() if m.lastindex >= 2 else ""
    if not unit_raw:
        return _ok(raw, (number, "Stk"))
    unit = _UNIT_SYNONYMS.get(unit_raw) or _UNIT_SYNONYMS.get(unit_raw.rstrip("."))
    if unit is None:
        return _unparsed(raw)
    return _ok(raw, (number, unit))


# --------------------------------------------------------------------------
# Dates / Liefertermin
# --------------------------------------------------------------------------

# Leading words that carry deadline semantics but not the date itself.
_DATE_PREFIX_RE = re.compile(
    r"^(?:(?:lieferung|liefertermin|termin|bis|zum|am|in|der|spätestens|"
    r"spaetestens|delivery date|delivery|by|until|till|before|latest|on)"
    r":?\s+)*", re.I)

# ISO week: "KW 34", "KW 34/2026" and the English "CW 34" / "week 34"
_KW_RE = re.compile(r"^(?:kw|cw|wk|week|calendar week)\s*(\d{1,2})"
                    r"(?:\s*[/.]\s*(\d{2,4}))?$", re.I)
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_NUMERIC_DATE_RE = re.compile(
    r"^(\d{1,2})\s*\.\s*(\d{1,2})(?:\s*\.\s*(\d{2,4})?)?$")
_MONTH_PART_RE = re.compile(
    r"^(anfang|mitte|ende|early|beginning of|start of|mid|middle of|late|"
    r"end of)?[\s-]*([a-zäöü]+)\s*(\d{4})?$", re.I)
_MONTH_PART_ALIASES = {"early": "anfang", "beginning of": "anfang",
                       "start of": "anfang", "mid": "mitte",
                       "middle of": "mitte", "late": "ende", "end of": "ende"}
# a named month with its day: "13 November 2026", "13. November 2026",
# "13th Nov 2026", "November 13, 2026" — unambiguous, unlike 13/11/2026
_DAY_MONTH_RE = re.compile(
    r"^(\d{1,2})(?:st|nd|rd|th)?\.?\s+([a-zäöü]+)\.?,?\s*(\d{4})?$", re.I)
_MONTH_DAY_RE = re.compile(
    r"^([a-zäöü]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(\d{4})?$", re.I)
# an explicit span, both ends full dates WITH their year ("17.08.2026 bis
# 21.08.2026", or ISO) — the form format_liefertermin writes for a range
# no customer phrase describes; nothing is inferred on either side
_DATE_SPAN_RE = re.compile(r"^(\S+)\s+bis\s+(\S+)$", re.I)
_FULL_DATE_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")


def _year4(y: int) -> int:
    return y + 2000 if y < 100 else y


def _month_range(year, month, part=None):
    last = calendar.monthrange(year, month)[1]
    if part == "anfang":
        return date(year, month, 1), date(year, month, 10)
    if part == "mitte":
        return date(year, month, 11), date(year, month, 20)
    if part == "ende":
        return date(year, month, 21), date(year, month, last)
    return date(year, month, 1), date(year, month, last)


def _full_date(text: str) -> date | None:
    m = _FULL_DATE_RE.match(text)
    try:
        if m:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if _ISO_DATE_RE.match(text):
            return date.fromisoformat(text)
    except ValueError:
        return None
    return None


def normalize_date(text, ref: date) -> Norm:
    """ref = the inquiry's receipt date; used for year inference (a date
    already past rolls to next year) — never the wall clock."""
    raw = _clean(text)
    stripped = _DATE_PREFIX_RE.sub("", raw).strip().rstrip(".") or raw
    low = " ".join(stripped.lower().split())

    if low in _ASAP or raw.lower() in _ASAP:
        return _ok(raw, (ref.isoformat(), ref.isoformat()))

    # our own canonical form must round-trip (labels, replayed predictions)
    m = _ISO_DATE_RE.match(stripped)
    if m:
        try:
            d = date.fromisoformat(stripped)
        except ValueError:
            return _unparsed(raw)
        return _ok(raw, (d.isoformat(), d.isoformat()))

    m = _DATE_SPAN_RE.match(stripped)
    if m:
        ends = [_full_date(part) for part in m.groups()]
        if None in ends or ends[1] < ends[0]:
            return _unparsed(raw)
        return _ok(raw, (ends[0].isoformat(), ends[1].isoformat()))

    m = _KW_RE.match(stripped)
    if m:
        week = int(m.group(1))
        if not 1 <= week <= 53:
            return _unparsed(raw)
        years = ([_year4(int(m.group(2)))] if m.group(2)
                 else [ref.year, ref.year + 1])
        for year in years:
            try:
                start = date.fromisocalendar(year, week, 1)
                end = date.fromisocalendar(year, week, 7)
            except ValueError:
                continue
            if end >= ref or m.group(2):
                return _ok(raw, (start.isoformat(), end.isoformat()))
        return _unparsed(raw)

    m = _NUMERIC_DATE_RE.match(stripped)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        years = ([_year4(int(m.group(3)))] if m.group(3)
                 else [ref.year, ref.year + 1])
        for year in years:
            try:
                d = date(year, month, day)
            except ValueError:
                continue
            if d >= ref or m.group(3):
                return _ok(raw, (d.isoformat(), d.isoformat()))
        return _unparsed(raw)

    m = _MONTH_PART_RE.match(low)
    if m:
        month = _MONTHS.get(m.group(2))
        if month:
            part = m.group(1)
            part = _MONTH_PART_ALIASES.get(part, part) if part else None
            years = ([int(m.group(3))] if m.group(3)
                     else [ref.year, ref.year + 1])
            for year in years:
                start, end = _month_range(year, month, part)
                if end >= ref or m.group(3):
                    return _ok(raw, (start.isoformat(), end.isoformat()))

    m = _DAY_MONTH_RE.match(low)
    day_month = (m.group(1), m.group(2), m.group(3)) if m else None
    if day_month is None:
        m = _MONTH_DAY_RE.match(low)
        if m:
            day_month = (m.group(2), m.group(1), m.group(3))
    if day_month is not None:
        day, month = int(day_month[0]), _MONTHS.get(day_month[1])
        if month:
            years = ([int(day_month[2])] if day_month[2]
                     else [ref.year, ref.year + 1])
            for year in years:
                try:
                    d = date(year, month, day)
                except ValueError:
                    continue
                if d >= ref or day_month[2]:
                    return _ok(raw, (d.isoformat(), d.isoformat()))
            return _unparsed(raw)
    return _unparsed(raw)


_MONTH_NAMES_DE = ("Januar", "Februar", "März", "April", "Mai", "Juni",
                   "Juli", "August", "September", "Oktober", "November",
                   "Dezember")


def format_liefertermin(value) -> str:
    """(start, end) pair -> the German text normalize_date reads back as
    EXACTLY that pair, whatever the reference date: a day '17.08.2026',
    an ISO week 'KW 34/2026', a month (part) 'Ende Juli 2027', any other
    span '17.08.2026 bis 21.08.2026'. The review edit field starts from
    it — clicking an uncertain date and pressing OK is how a reviewer
    confirms it, and the ISO pair joined with ' / ' was refused (422)."""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return str(value)
    try:
        start, end = (date.fromisoformat(str(v)) for v in value)
    except ValueError:
        return " – ".join(str(v) for v in value)
    if start == end:
        return f"{start:%d.%m.%Y}"
    if start.weekday() == 0 and end == start + timedelta(days=6):
        week = start.isocalendar()
        return f"KW {week.week}/{week.year}"
    if (start.year, start.month) == (end.year, end.month):
        name = f"{_MONTH_NAMES_DE[start.month - 1]} {start.year}"
        for part in (None, "anfang", "mitte", "ende"):
            if _month_range(start.year, start.month, part) == (start, end):
                return f"{part.capitalize()} {name}" if part else name
    if end < start:
        return f"{start:%d.%m.%Y} – {end:%d.%m.%Y}"
    return f"{start:%d.%m.%Y} bis {end:%d.%m.%Y}"


# --------------------------------------------------------------------------
# Medium
# --------------------------------------------------------------------------

_MEDIUM_PREFIX_RE = re.compile(
    r"^(?:(?:für|fuer|den|die|das|im|in|der|zur|zum|am)\s+)*", re.I)

# "Heißwasser 130°C": the temperature is its own field (contract v4); a
# medium that carries it verbatim must still fold to the bare medium, or
# the same fact would grade differently depending on where the reader
# drew the span.
_MEDIUM_TEMP_RE = re.compile(
    r"[,;]?\s*(?:(?:max(?:imal)?\.?|bis(?:\s+zu)?|ca\.?|t\s*-?\s*max\.?)\s*)?"
    r"[+\-−–]?\s?\d{1,4}(?:[.,]\d{1,2})?\s*"
    r"(?:°\s*c(?:elsius)?\b|grad(?:\s*c(?:elsius)?\b)?|°)", re.I)


def normalize_medium(text) -> Norm:
    raw = _clean(text)
    if not raw:
        return _unparsed(raw)
    stripped = _MEDIUM_TEMP_RE.sub(" ", raw).strip(" ,;") or raw
    low = " ".join(_MEDIUM_PREFIX_RE.sub("", stripped.lower()).split())
    if not low:
        return _unparsed(raw)
    return _ok(raw, _MEDIUM_SYNONYMS.get(low, low))


# --------------------------------------------------------------------------
# Temperatur — contract v4 (ratified 2026-09-25): OPTIONAL per position,
# never asked for; feeds the matcher's T-max check. Pair convention like
# liefertermin: (min_c, max_c), an end the customer did not state is None.
# --------------------------------------------------------------------------

_T_NUM = r"([+-]?\s?\d{1,4}(?:[.,]\d{1,2})?)"
_T_UNIT = r"(?:\s*°c)?"
_T_RANGE_RE = re.compile(
    rf"{_T_NUM}{_T_UNIT}\s*(bis|\.\.\.?|-|/)\s*{_T_NUM}{_T_UNIT}")
_T_MAX_RE = re.compile(
    rf"(?:maximal|max\.?|höchstens|hoechstens|\bbis(?:\s+zu)?|<=?|≤|"
    rf"\bt\s*-?\s*max\.?)\s*[:=]?\s*{_T_NUM}{_T_UNIT}")
_T_MIN_RE = re.compile(
    rf"(?:minimal|mindestens|min\.?|\bab|>=?|≥|\bt\s*-?\s*min\.?)"
    rf"\s*[:=]?\s*{_T_NUM}{_T_UNIT}")
_T_SINGLE_RE = re.compile(rf"{_T_NUM}\s*°c")
_T_BARE_RE = re.compile(rf"^\s*{_T_NUM}\s*$")
_T_FOREIGN_UNIT_RE = re.compile(r"°\s*f\b|fahrenheit|kelvin|\d\s*k\b")


def _temp_prep(text: str) -> str:
    s = str(text).lower()
    for dash in ("−", "–", "—"):
        s = s.replace(dash, "-")
    s = s.replace("…", "...")
    # every °C spelling -> one marker; bare "Grad" is Celsius in the trade
    s = re.sub(r"°\s*c(?:elsius)?\b|(?<![a-zäöü])grad(?:\s*c(?:elsius)?\b)?"
               r"|(?<![a-zäöü])celsius\b|°(?!\s*f)|(?<=\d)\s?c\b", " °c ", s)
    return " ".join(s.split())


def _temp_value(s: str):
    num = Decimal(s.replace(" ", "").replace(",", "."))
    return int(num) if num == num.to_integral_value() else float(num)


def normalize_temperatur(text) -> Norm:
    """'bis 120 °C' -> (None, 120) · '-10…+90°C' -> (-10, 90) · 'max. 180
    Grad' -> (None, 180) · 'Heißwasser 130°C' -> (130, 130) · '90/70 °C'
    (Vorlauf/Rücklauf) -> (70, 90). Several statements in one value
    combine to their envelope; an end stays None when any statement
    leaves it open. °F/Kelvin are recognized and NOT converted — flagged."""
    raw = _clean(text)
    s = _temp_prep(raw)
    if not s or _T_FOREIGN_UNIT_RE.search(s):
        return _unparsed(raw)
    statements = []
    for pattern, kind in ((_T_RANGE_RE, "range"), (_T_MAX_RE, "max"),
                          (_T_MIN_RE, "min"), (_T_SINGLE_RE, "single")):
        for m in pattern.finditer(s):
            try:
                if kind == "range":
                    lo, hi = _temp_value(m.group(1)), _temp_value(m.group(3))
                    if m.group(2) == "/":        # "90/70": flow/return pair
                        lo, hi = min(lo, hi), max(lo, hi)
                    if lo > hi:
                        return _unparsed(raw)    # "90 bis 20": never guessed
                elif kind == "max":
                    lo, hi = None, _temp_value(m.group(1))
                elif kind == "min":
                    lo, hi = _temp_value(m.group(1)), None
                else:
                    lo = hi = _temp_value(m.group(1))
            except InvalidOperation:
                return _unparsed(raw)
            statements.append((lo, hi))
        # consumed spans cannot count twice ("bis 120 °C" is one statement)
        s = pattern.sub(lambda m: " " * len(m.group(0)), s)
    if not statements:
        m = _T_BARE_RE.match(_temp_prep(raw))
        if not m:
            return _unparsed(raw)
        value = _temp_value(m.group(1))
        return _ok(raw, (value, value))
    lo = (min(st[0] for st in statements)
          if all(st[0] is not None for st in statements) else None)
    hi = (max(st[1] for st in statements)
          if all(st[1] is not None for st in statements) else None)
    if lo is None and hi is None:
        return _unparsed(raw)
    return _ok(raw, (lo, hi))


def format_temperatur(value, lang: str = "de") -> str:
    """(min, max) pair -> German display ('max. 120 °C', '-10 bis 90 °C',
    '90 °C'); the one rendering UI, drafts and reasoning share. lang
    'en' is for English customer drafts only ('-10 to 90 °C', decimal
    point): the reviewer side keeps the German form edit_spec parses."""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return str(value)
    lo, hi = value
    english = lang == "en"

    def num(v):
        return str(v) if english else str(v).replace(".", ",")
    if lo is None and hi is None:
        return "—"
    if lo is None:
        return f"max. {num(hi)} °C"
    if hi is None:
        return f"min. {num(lo)} °C"
    if lo == hi:
        return f"{num(hi)} °C"
    return f"{num(lo)} {'to' if english else 'bis'} {num(hi)} °C"


# --------------------------------------------------------------------------
# Lieferadresse — contract v4, inquiry-level. The model copies the text
# verbatim; street/PLZ/Ort/Land are split HERE, deterministically, and
# only where the text makes them unambiguous (flag-never-guess: a 4-digit
# PLZ is AT or CH, so the country comes only from an explicit marker).
# --------------------------------------------------------------------------

_PLZ_RE = re.compile(
    r"(?:(?<![\w-])(?P<cc>A|AT|D|DE|CH|FL|LI)\s?[-–]\s?)?(?<!\d)"
    r"(?P<plz>\d{4,5})\s+(?P<ort>[A-Za-zÄÖÜäöüß][\wÄÖÜäöüß .()/-]*)$")
_STREET_RE = re.compile(
    r"^(?P<street>.*[A-Za-zÄÖÜäöüß.])\s+"
    r"(?P<nr>\d{1,4}\s?[a-zA-Z]?(?:\s?[-/]\s?\d{1,4}\s?[a-zA-Z]?)?)$")


def _fold_address_part(text: str | None) -> str | None:
    if text is None:
        return None
    folded = " ".join(text.lower().replace("ß", "ss").split())
    folded = re.sub(r"str(?:asse|\.)(?=\s|$)", "str", folded)
    return folded


def parse_address(text) -> dict:
    """Verbatim delivery address -> {text, zusatz, strasse, plz, ort,
    land, parsed}. parsed=False means only the verbatim text is
    trustworthy — the reviewer reads it, nothing is split by guesswork."""
    raw = _clean(text) if text is not None else ""
    result = {"text": raw, "zusatz": None, "strasse": None, "plz": None,
              "ort": None, "land": None, "parsed": False}
    segments = [seg.strip(" .:") for seg in re.split(r"[\n,;·|]+", raw)]
    segments = [seg for seg in segments if seg]
    countries, rest = set(), []
    for seg in segments:
        code = _COUNTRY_WORDS.get(seg.lower())
        if code:
            countries.add(code)
        else:
            rest.append(seg)
    plz_hits = []
    for index, seg in enumerate(rest):
        # the PLZ may share its segment with the street ("Am Hafen 7 28197
        # Bremen"): search, and hand the prefix over as the street part
        for m in _PLZ_RE.finditer(seg):
            plz_hits.append((index, m))
            break
    if len(plz_hits) != 1:
        return result                  # none or several: never picked
    index, m = plz_hits[0]
    ort = m.group("ort").strip()
    trailing = [w for w in _COUNTRY_WORDS
                if len(w) > 2 and ort.lower().endswith(" " + w)]
    if trailing:
        word = max(trailing, key=len)
        countries.add(_COUNTRY_WORDS[word])
        ort = ort[: -len(word)].strip()
    if m.group("cc"):
        countries.add(_COUNTRY_PREFIX[m.group("cc").lower()])
    prefix = rest[index][: m.start()].strip(" ,")
    street_candidates = ([prefix] if prefix else []) + (
        [rest[index - 1]] if index > 0 and not prefix else [])
    street = None
    for candidate in street_candidates:
        sm = _STREET_RE.match(candidate)
        if sm:
            street = f"{sm.group('street').strip()} {sm.group('nr').strip()}"
            break
    used = {index} | ({index - 1} if street and not prefix else set())
    zusatz = [seg for i, seg in enumerate(rest) if i not in used]
    result.update(
        zusatz=", ".join(zusatz) or None, strasse=street,
        plz=m.group("plz"), ort=ort or None,
        land=next(iter(countries)) if len(countries) == 1 else None,
        parsed=bool(ort))
    return result


def address_key(parts: dict) -> tuple:
    """Exact-match identity for grading: parsed parts folded; an
    unparseable address compares by its folded verbatim text."""
    if parts.get("plz") and parts.get("ort"):
        return (OK, (_fold_address_part(parts.get("strasse")),
                     parts["plz"], _fold_address_part(parts["ort"]),
                     parts.get("land")))
    return (UNPARSED, _fold_address_part(parts.get("text") or ""))


def normalize_lieferadresse(text) -> Norm:
    parts = parse_address(text)
    if not parts["parsed"]:
        return _unparsed(parts["text"])
    return _ok(parts["text"], address_key(parts)[1])


# --------------------------------------------------------------------------
# Dispatch — grader and validation entry point
# --------------------------------------------------------------------------

NORMALIZERS = {
    "dn": normalize_dn,
    "pn": normalize_pn,
    "werkstoff": normalize_werkstoff,
    "anschluss": normalize_anschluss,
    "medium": normalize_medium,
    "temperatur": normalize_temperatur,
    "lieferadresse": normalize_lieferadresse,
}

# Fields whose canonical value is ONE value shaped as a 2-element pair —
# stored as a JSONB array like a candidate list, but never a candidate
# set. Storage, grading and review edits all branch on this one tuple.
PAIR_FIELDS = ("liefertermin", "temperatur")


# dictionary terms whose candidate SET a stored list can be written as
# ("Gewinde" -> [AG, IG]; the joined 'AG / IG' is no reading of anything)
_SET_TERMS = {"anschluss": _ANSCHLUSS_SYNONYMS,
              "werkstoff": _WERKSTOFF_SYNONYMS}


def format_spec(field_name: str, value) -> str:
    """A stored spec value as the text the review edit field starts
    from, chosen so that normalize(field_name, text) gives back exactly
    the stored value: re-submitting it unchanged is how a reviewer
    CONFIRMS an uncertain reading, and a text the normalizer refuses made
    that confirmation impossible (liefertermin pairs, anschluss 'AG / IG',
    werkstoff 'GG20 / GG25'). Falls back to a plain rendering only when
    no text reads back as the value."""
    if value is None:
        return ""
    if field_name == "temperatur":
        return format_temperatur(value)
    if field_name in ("liefertermin", "date"):
        return format_liefertermin(value)
    if not isinstance(value, (list, tuple)):
        return str(value)
    joined = " / ".join(str(v) for v in value)
    wanted = frozenset(str(v) for v in value)
    options = [joined] + [
        term.capitalize() for term, candidates
        in _SET_TERMS.get(field_name, {}).items()
        if frozenset(candidates) == wanted]
    for text in options:
        norm = normalize(field_name, text)
        if (norm.status == AMBIGUOUS
                and frozenset(str(c) for c in norm.candidates) == wanted):
            return text
    return joined


def normalize(field_name: str, text, ref: date | None = None) -> Norm:
    """Normalize a value for a field_requirement field (or quantity/date).
    Unknown field names normalize as lowercased text — new families can add
    fields as data without touching this module."""
    if field_name == "quantity":
        return normalize_quantity(text)
    if field_name in ("date", "liefertermin"):
        if ref is None:
            raise ValueError("date normalization requires a reference date")
        return normalize_date(text, ref)
    fn = NORMALIZERS.get(field_name, normalize_medium)
    return fn(text)

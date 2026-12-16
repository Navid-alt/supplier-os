"""Catalog matcher — an explicitly ordered layer pipeline, deterministic,
reasoning written at creation time (D3: never reconstructed post-hoc).

Layers:
  0. article    catalog article numbers found in the position's verbatim
                text (pinned batch). An EXACT, unique hit auto-chooses —
                but only when no stated attribute contradicts the product;
                a contradiction opens the choice and says why. A near-miss
                (one edit/transposition) is a proposal ("Tippfehler?"),
                never a choice.
  1. attribute  exact comparison of stated specs against catalog
                attributes. Auto-chooses only when every stated core
                attribute matches exactly one product. Candidate-set
                werkstoff resolves here by catalog reality: one member in
                stock -> resolved, noted in the reasoning; several ->
                ranked candidates, human chooses.
  2. fuzzy      rapidfuzz text similarity of the position's source text
                against product names/descriptions. Proposes, NEVER
                chooses.
  3. semantic   DEFERRED (ratified 2026-07-22): same interface — positions
                in, scored candidates out — built as a measured
                mini-project when a real pilot catalog provides its eval
                data. Unqualified semantic matching fails dangerous.

Cross-cutting guards, every layer:
  - uncertain reading: an attribute the extractor read below the
    confidence threshold (position["uncertain"]) never carries an
    auto-choice — the unique hit stays open and names the field.
  - temperature: a stated operating temperature is checked against the
    product's T-max (catalog attribute, or a configured exclusion rule)
    and its T-min when known — every stated end against both limits, so
    a one-sided 'ab 130 °C' still meets the T-max.
    Too low -> EXCLUDED, listed as 'ausgeschlossen' with the reason,
    never silently dropped and never priced; unknown T-max -> no
    auto-choice ('T-max nicht im Katalog — prüfen').

No match at all = an honest empty result, flagged downstream — never the
nearest product silently substituted.
"""

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator
from rapidfuzz import fuzz, process
from rapidfuzz.distance import OSA

from app.normalization import OK, is_quantity_unit, normalize_temperatur

CORE_ATTRS = ("dn", "pn", "werkstoff")   # must all match for auto-choose
SOFT_ATTRS = ("anschluss",)              # must match WHEN stated
TEMP_FIELD = "temperatur"                # checked against product T-max
FUZZY_MIN_SCORE = 60
FUZZY_TOP_N = 3

ARTICLE_LAYER = "artikelnummer"
EXCLUDED_LAYER = "ausgeschlossen"        # listed, never priced, never auto
# An article number shorter than this never counts: DN/PN values, pieces
# and Werkstoffnummern ("1.4408" -> "14408") are all shorter, so none of
# them can ever be read as an article number.
ARTNO_MIN_LEN = 6

_ATTR_LABEL = {"dn": "DN", "pn": "PN", "werkstoff": "Werkstoff",
               "anschluss": "Anschluss"}


@dataclass(frozen=True)
class Candidate:
    product_id: object
    article_no: str
    score: float
    layer: str
    reasoning: str
    chosen: bool = False


@dataclass(frozen=True)
class PositionMatch:
    line_no: int
    candidates: list = field(default_factory=list)

    @property
    def chosen(self):
        return next((c for c in self.candidates if c.chosen), None)


# Spec-list semantics differ by field. werkstoff candidate sets are
# DISJUNCTIVE (V4A -> 1.4404 OR 1.4408: any member satisfies the
# customer's term). A dual pressure rating ("PN10/16") is CONJUNCTIVE:
# the customer names a valve covering BOTH classes and their actual
# flange class is unknown — a product serving only one class must never
# match silently (a PN10-only valve quoted for a PN16 system).
CONJUNCTIVE_LIST_ATTRS = frozenset({"pn"})

# A third shape, distinct from both. A werkstoff set is an EQUIVALENCE set:
# "V4A" is satisfied by 1.4404 or 1.4408, so resolving it against catalog
# reality answers the customer's own term. "Gewinde" is not that — it
# resolves to {IG, AG}, two mutually exclusive connections, exactly one of
# which fits the customer's pipe, and the mail never said which. Picking
# the member we happen to stock is a guess about the REQUIREMENT, not a
# lookup: it auto-chose a male-threaded valve for a customer who may need
# female. Such a spec still narrows the shortlist, but it can never
# auto-choose — the human answers which variant is meant.
EXCLUSIVE_LIST_ATTRS = frozenset({"anschluss"})


def _value_matches(spec_value, product_value, conjunctive=False):
    """Scalars must be equal. Product values may be lists (dual-rated
    articles): a scalar spec matches any member. Spec lists match
    disjunctively (any member) except for CONJUNCTIVE_LIST_ATTRS, where
    the product must cover EVERY member — flag-never-guess."""
    if isinstance(spec_value, list):
        if conjunctive:
            if isinstance(product_value, list):
                return set(spec_value) <= set(product_value)
            return False
        if isinstance(product_value, list):
            return any(v in product_value for v in spec_value)
        return product_value in spec_value
    if isinstance(product_value, list):
        return spec_value in product_value
    return spec_value == product_value


def _fmt_attr(value):
    return "/".join(map(str, value)) if isinstance(value, list) else value


def _fmt_num(value) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).replace(".", ",")


# --------------------------------------------------------------------------
# Uncertain readings (principle 5 in the backend)
# --------------------------------------------------------------------------

def _uncertain_relevant(position: dict) -> dict:
    """Stated, match-relevant fields the extractor read below threshold.
    A low-confidence medium or date carries no product choice, so only
    attributes the matcher compares (and the temperature it checks)
    count here; the position flag itself covers every field."""
    specs = position.get("specs") or {}
    uncertain = position.get("uncertain") or {}
    return {f: uncertain[f] for f in sorted(uncertain)
            if f in CORE_ATTRS + SOFT_ATTRS + (TEMP_FIELD,)
            and specs.get(f) is not None}


def _fmt_uncertain(uncertain: dict) -> str:
    parts = []
    for name, conf in uncertain.items():
        shown = ("ohne Konfidenz" if conf is None
                 else f"{float(conf):.2f}".replace(".", ","))
        parts.append(f"{name} ({shown})")
    return "unsicher erkannt: " + ", ".join(parts)


# --------------------------------------------------------------------------
# Temperature: product T-max + configured exclusion rules
# --------------------------------------------------------------------------

class TemperatureLimit(BaseModel):
    """One deterministic exclusion rule, e.g. 'Messing-Kugelhähne max.
    110 °C'. when: product_family and/or product attribute conditions
    (scalar or any-of list); every condition must hold on a KNOWN product
    value — an unknown value never lets a rule claim a product."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    when: dict = Field(min_length=1)
    max_c: float | None = None
    min_c: float | None = None

    @model_validator(mode="after")
    def _states_a_limit(self):
        if self.max_c is None and self.min_c is None:
            raise ValueError(f"rule {self.name!r} states neither max_c "
                             "nor min_c")
        return self


class MatchingRules(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    temperature_limits: tuple[TemperatureLimit, ...] = ()


_EMPTY_RULES = MatchingRules()


RULES_PATH = (Path(__file__).resolve().parent.parent / "config"
              / "matching_rules.json")


@lru_cache(maxsize=8)
def _load_rules_cached(path: str, _mtime_ns: int) -> MatchingRules:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    # keys starting with '_' are documentation (JSON has no comments);
    # anything else unknown fails LOUD — a typo'd rule that silently never
    # applies would quote a product outside its temperature rating
    data = {k: v for k, v in data.items() if not k.startswith("_")}
    return MatchingRules.model_validate(data)


def load_matching_rules(path: Path | None = None) -> MatchingRules:
    """config/matching_rules.json (per-deployment, optional; the committed
    .example documents the shape). Absent = no rules — empty by default."""
    target = Path(path) if path is not None else RULES_PATH
    if not target.exists():
        return MatchingRules()
    return _load_rules_cached(str(target), target.stat().st_mtime_ns)


def _rule_applies(rule: TemperatureLimit, product: dict) -> bool:
    attrs = product.get("attributes") or {}
    for key, wanted in rule.when.items():
        actual = (product.get("product_family") if key == "product_family"
                  else attrs.get(key))
        if actual is None:
            return False
        allowed = wanted if isinstance(wanted, list) else [wanted]
        actual_values = actual if isinstance(actual, list) else [actual]
        if not any(str(a) == str(w) for a in actual_values for w in allowed):
            return False
    return True


# Catalog attribute keys carrying a temperature rating. The seed catalog
# stores t_max_c (numeric); the DATANORM importer stores the D-record
# Merkmale verbatim ("max. Temp.: -10 bis +450 Grad C" -> max_temp,
# "Einsatz v.: -10 bis +300 Grad C" -> einsatz_von). A single value under
# a max key IS the maximum; einsatz_von counts only when it names a
# temperature unit (it is a generic 'use range' Merkmal). 'limit' keys
# ("Temp.-Grenze", "Mediumtemperatur" Merkmale -> temp_grenze /
# medium_temp) need the unit too, and a single value is the maximum.
_PRODUCT_TEMP_KEYS = (("t_max_c", "max"), ("max_temp", "max"),
                      ("einsatz_von", "range"), ("temp_grenze", "limit"),
                      ("medium_temp", "limit"))


def product_temperature(product: dict, rules: MatchingRules) -> dict:
    """The product's binding temperature limits: {lo, hi, hi_source}.
    Several statements -> the STRICTEST binds (lowest max, highest min);
    a configured rule can only tighten what the catalog says."""
    attrs = product.get("attributes") or {}
    his, los = [], []
    for key, kind in _PRODUCT_TEMP_KEYS:
        raw = attrs.get(key)
        if raw is None:
            continue
        if kind in ("range", "limit") and not re.search(r"grad|°", str(raw),
                                                         re.I):
            continue
        norm = normalize_temperatur(str(raw))
        if norm.status != OK or not isinstance(norm.value, tuple):
            continue
        lo, hi = norm.value
        if kind in ("max", "limit") and lo == hi:
            lo = None
        if hi is not None:
            his.append((hi, "Katalog"))
        if lo is not None:
            los.append(lo)
    for rule in rules.temperature_limits:
        if _rule_applies(rule, product):
            if rule.max_c is not None:
                his.append((rule.max_c, f"Regel „{rule.name}“"))
            if rule.min_c is not None:
                los.append(rule.min_c)
    best_hi = min(his, key=lambda t: t[0]) if his else (None, None)
    return {
        "hi": best_hi[0],
        "hi_source": best_hi[1],
        "lo": max(los) if los else None,
    }


@dataclass(frozen=True)
class TempVerdict:
    status: str          # ok | excluded | unknown
    text: str


def _temperature_check(specs: dict, product: dict,
                       rules: MatchingRules) -> TempVerdict | None:
    """Every stated end is compared against BOTH product limits. A
    one-sided statement is still a temperature the product meets:
    'ab 130 °C' (130, None) means at least 130 °C, so a product rated to
    120 °C is out; 'bis -40 °C' (None, -40) reaches -40 °C, so a product
    whose range starts at -10 °C is out. Only the stated end used to be
    compared with 'its' limit, and a one-sided value skipped the other
    comparison entirely — a confident wrong product. The warmest stated
    value must be <= T-max (unknown T-max -> 'unknown', no auto-choice);
    the coldest stated value must be >= T-min when the catalog names
    one."""
    stated = specs.get(TEMP_FIELD)
    if not isinstance(stated, (list, tuple)) or len(stated) != 2:
        return None
    s_lo, s_hi = stated
    if s_lo is None and s_hi is None:
        return None
    warmest = s_hi if s_hi is not None else s_lo
    coldest = s_lo if s_lo is not None else s_hi
    limits = product_temperature(product, rules)
    parts = []
    if limits["hi"] is None:
        return TempVerdict("unknown", "T-max nicht im Katalog — prüfen")
    source = ("" if limits["hi_source"] == "Katalog"
              else f" ({limits['hi_source']})")
    if limits["hi"] < warmest:
        return TempVerdict(
            "excluded", f"T-max {_fmt_num(limits['hi'])} °C < "
                        f"{_fmt_num(warmest)} °C ✗{source}")
    parts.append(f"T-max {_fmt_num(limits['hi'])} °C ≥ "
                 f"{_fmt_num(warmest)} °C ✓{source}")
    if limits["lo"] is not None:
        if limits["lo"] > coldest:
            return TempVerdict(
                "excluded", f"T-min {_fmt_num(limits['lo'])} °C > "
                            f"{_fmt_num(coldest)} °C ✗")
        parts.append(f"T-min {_fmt_num(limits['lo'])} °C ≤ "
                     f"{_fmt_num(coldest)} °C ✓")
    return TempVerdict("ok", "  ".join(parts))


# --------------------------------------------------------------------------
# Layer 1: attributes
# --------------------------------------------------------------------------

def _attr_parts(specs, stated, attrs, unique) -> list[str]:
    parts = []
    for a in stated:
        value = specs[a]
        product_value = attrs.get(a)
        if isinstance(value, list):
            joined = "/".join(map(str, value))
            if a in CONJUNCTIVE_LIST_ATTRS:
                parts.append(f"{a}={_fmt_attr(product_value)} "
                             f"(deckt {joined} ab) ✓")
            elif a in EXCLUSIVE_LIST_ATTRS:
                # never "einzige Übereinstimmung": stock does not
                # settle which of two exclusive variants was meant
                parts.append(f"{a}={_fmt_attr(product_value)} "
                             f"(Anfrage nennt {joined} — Variante "
                             f"unbestätigt) ⚠")
            elif unique:
                parts.append(f"{a}={_fmt_attr(product_value)} "
                             f"(aus {joined}"
                             f" einzige Übereinstimmung im Sortiment) ✓")
            else:
                parts.append(f"{a}={_fmt_attr(product_value)} "
                             f"(aus {joined}) ✓")
        elif isinstance(product_value, list):
            parts.append(f"{a}={_fmt_attr(product_value)} "
                         f"(erfüllt {value}) ✓")
        else:
            parts.append(f"{a}={value} ✓")
    return parts


def _attribute_layer(position: dict, products: list,
                     rules: MatchingRules = _EMPTY_RULES
                     ) -> list[Candidate]:
    specs = position.get("specs") or {}
    family = position.get("product_family")
    stated = [a for a in CORE_ATTRS + SOFT_ATTRS if specs.get(a) is not None]
    if not stated or family is None:
        return []
    hits = []
    for product in products:
        if product["product_family"] != family:
            continue
        attrs = product["attributes"]
        if all(_value_matches(specs[a], attrs.get(a),
                              a in CONJUNCTIVE_LIST_ATTRS)
               for a in stated):
            hits.append(product)
    # temperature screen: a product rated below the stated temperature is
    # set aside WITH its reason — listed, never chosen, never priced
    valid, excluded = [], []
    for product in hits:
        verdict = _temperature_check(specs, product, rules)
        if verdict is not None and verdict.status == "excluded":
            excluded.append((product, verdict))
        else:
            valid.append((product, verdict))
    candidates = []
    core_stated = [a for a in CORE_ATTRS if specs.get(a) is not None]
    # an unresolved either/or spec blocks auto-choose even on a unique hit
    unresolved = [a for a in stated
                  if a in EXCLUSIVE_LIST_ATTRS and isinstance(specs[a], list)]
    uncertain = _uncertain_relevant(position)
    temp_unknown = any(v is not None and v.status == "unknown"
                       for _, v in valid)
    auto = (len(valid) == 1 and len(core_stated) == len(CORE_ATTRS)
            and not unresolved and not uncertain and not temp_unknown)
    # Open sets name what actually separates the candidates (sub-variant
    # attributes the customer never states: Sieb, Kegelausführung, ...) —
    # computed here, deterministically, at creation time. The reviewer
    # answers a named question instead of comparing rows.
    diff_keys: list[str] = []
    if len(valid) > 1:
        # stated attrs are NOT excluded: with product-side lists two hits
        # can both satisfy a stated spec yet differ (pn=[25,40] vs pn=40)
        # — that difference must be nameable too.
        seen = {k for p, _ in valid for k in p["attributes"]}
        diff_keys.extend(
            key for key in sorted(seen)
            if len({str(p["attributes"].get(key)) for p, _ in valid}) > 1
        )
        diff_keys = diff_keys[:3]
    for product, verdict in valid:
        attrs = product["attributes"]
        parts = _attr_parts(specs, stated, attrs, unique=len(valid) == 1)
        if verdict is not None and verdict.text:
            parts.append(verdict.text)
        suffix = ""
        if not auto:
            note = (f"{len(valid)} Kandidat{'en' if len(valid) != 1 else ''}"
                    f" — Auswahl offen")
            if uncertain:
                note += f" — {_fmt_uncertain(uncertain)}"
            if diff_keys:
                delta = ", ".join(f"{k}={_fmt_attr(attrs.get(k, '—'))}"
                                  for k in diff_keys)
                note += f"; unterscheidet sich: {delta}"
            suffix = f"  ({note})"
        candidates.append(Candidate(
            product_id=product["id"], article_no=product["article_no"],
            score=1.0, layer="attribute",
            reasoning="  ".join(parts) + suffix,
            chosen=auto,
        ))
    for product, verdict in excluded:
        parts = _attr_parts(specs, stated, product["attributes"],
                            unique=False)
        candidates.append(Candidate(
            product_id=product["id"], article_no=product["article_no"],
            score=0.0, layer=EXCLUDED_LAYER,
            reasoning=f"ausgeschlossen: {verdict.text}  " + "  ".join(parts),
        ))
    return candidates


# --------------------------------------------------------------------------
# Layer 2: fuzzy text
# --------------------------------------------------------------------------

def _fuzzy_layer(position: dict, products: list,
                 rules: MatchingRules = _EMPTY_RULES) -> list[Candidate]:
    specs = position.get("specs") or {}
    text = " ".join(str(v) for v in (
        position.get("free_text"),
        *(v for k, v in specs.items() if k != TEMP_FIELD)) if v)
    if not text.strip():
        return []
    family = position.get("product_family")
    scored = []
    for product in products:
        if family and product["product_family"] != family:
            continue
        target = f"{product['name']} {product.get('description') or ''}"
        ratio = fuzz.token_set_ratio(text.lower(), target.lower())
        if ratio >= FUZZY_MIN_SCORE:
            scored.append((ratio, product))
    scored.sort(key=lambda t: -t[0])
    out = []
    for ratio, p in scored[:FUZZY_TOP_N]:
        reasoning = (f"Textähnlichkeit {ratio:.0f}% zu \"{p['name']}\" — "
                     "kein exakter Attributtreffer, Auswahl offen")
        verdict = _temperature_check(specs, p, rules)
        if verdict is not None and verdict.status == "excluded":
            out.append(Candidate(
                product_id=p["id"], article_no=p["article_no"], score=0.0,
                layer=EXCLUDED_LAYER,
                reasoning=f"ausgeschlossen: {verdict.text}  {reasoning}"))
            continue
        if verdict is not None and verdict.text:
            reasoning += f"  {verdict.text}"
        out.append(Candidate(
            product_id=p["id"], article_no=p["article_no"],
            score=round(ratio / 100, 2), layer="fuzzy", reasoning=reasoning))
    return out


# --------------------------------------------------------------------------
# Layer 0: article numbers in the verbatim text
# --------------------------------------------------------------------------

_SEPARATORS_RE = re.compile(r"[\s.\-/]")
_TEXT_TOKEN_RE = re.compile(r"[0-9A-Za-zÄÖÜäöüß][0-9A-Za-zÄÖÜäöüß.\-/]*")
# tokens that are something else by construction: DN/PN/NW/KW values,
# dates, Werkstoffnummern, inch fractions
_NOT_ARTICLE_RE = re.compile(
    r"^(?:(?:dn|pn|nw|kw|en)\d.*|\d{1,2}\.\d{1,2}\.(?:\d{2}|\d{4})?"
    r"|\d\.\d{4}|\d{1,2}/\d{1,2})$", re.I)


# Digit groups separated by SPACES join into one number only right after
# an explicit article-number cue ("Art.-Nr. 4711 234 567"). Anywhere else
# adjacent numbers are separate facts — "20 | 16 | 1000" in a grid must
# never become article 20161000.
_ARTNO_CUES = frozenset((
    "artnr", "artikelnr", "artikelnummer", "bestellnr", "bestnr",
    "bestellnummer", "sachnr", "sachnummer", "matnr", "materialnr",
    "materialnummer", "typnr", "katalognr"))


def normalize_article_no(text: str) -> str:
    return _SEPARATORS_RE.sub("", str(text)).casefold()


def _after_cue(tokens: list[str], i: int) -> bool:
    one = normalize_article_no(tokens[i - 1]) if i >= 1 else ""
    two = (normalize_article_no(tokens[i - 2] + tokens[i - 1])
           if i >= 2 else "")
    return one in _ARTNO_CUES or two in _ARTNO_CUES


def _article_eligible(key: str) -> bool:
    return len(key) >= ARTNO_MIN_LEN and any(ch.isdigit() for ch in key)


@dataclass(frozen=True)
class ArticleIndex:
    """Stateless inverted index of normalized article numbers storing
    integer offsets into the caller's `products` sequence (never pinning
    product dicts in module-global memory)."""
    single: dict[str, list[int]]
    multi: dict[tuple[str, ...], list[int]]
    by_len: dict[int, list[str]]


def build_article_index(products: list) -> ArticleIndex:
    """Build an `ArticleIndex` once per batch and pass it into
    `match_position` / `identified_by_article`."""
    single: dict[str, list[int]] = {}
    multi: dict[tuple[str, ...], list[int]] = {}
    by_len: dict[int, set[str]] = {}
    for idx, product in enumerate(products):
        raw = str(product.get("article_no") or "").strip()
        key = normalize_article_no(raw)
        if not _article_eligible(key):
            continue
        tokens = tuple(normalize_article_no(t) for t in raw.split())
        if len(tokens) > 1:
            multi.setdefault(tokens, []).append(idx)
        single.setdefault(key, []).append(idx)
        by_len.setdefault(len(key), set()).add(key)
    return ArticleIndex(
        single=single,
        multi=multi,
        by_len={n: sorted(keys) for n, keys in by_len.items()},
    )


def _text_token_spans(text: str) -> list[tuple[str, int, int]]:
    """(token, start, end) with the edge separators stripped — the spans
    say what stood BETWEEN two tokens ('1005000801, 2' has a comma)."""
    out = []
    for m in _TEXT_TOKEN_RE.finditer(text or ""):
        raw = m.group(0)
        token = raw.strip(".-/")
        if not token:
            continue
        start = m.start() + (len(raw) - len(raw.lstrip(".-/")))
        out.append((token, start, start + len(token)))
    return out


def _text_tokens(text: str) -> list[str]:
    return [t for t, _, _ in _text_token_spans(text)]


def _spaced_only(text: str, spans, i: int, n: int) -> bool:
    """Tokens i..i+n-1 are separated by whitespace only. A comma, a
    parenthesis or a dash between two digit groups makes them separate
    facts ('Art.-Nr. 1005000801, 2 Stück' is an article and a count)."""
    return all(not text[spans[k][2]:spans[k + 1][1]].strip()
               for k in range(i, i + n - 1))


def _cued_join(text: str, spans, i: int, n: int, tup: tuple) -> str | None:
    """Digit groups right after an article-number cue fold into one
    number ('Art.-Nr. 4711 234 567') — but only when they can BE groups
    of one number: plain digits, separated by spaces alone, every group
    after the first at least 3 digits long (a 1-2 digit group is how a
    quantity looks: 'Art.-Nr. 1005000801 2 Stk' must never become the
    real, different article 10050008012), and the last group not
    followed by a unit word ('... 567 100 Stück')."""
    if not all(t.isdigit() for t in tup) or any(len(t) < 3 for t in tup[1:]):
        return None
    if not _spaced_only(text, spans, i, n):
        return None
    if i + n < len(spans) and is_quantity_unit(spans[i + n][0]):
        return None
    return "".join(tup)


def _article_hits(text: str, products: list,
                  index: ArticleIndex | None = None):
    """-> (exact: [(written, product)], near: [(written, product)]).
    Exact: a single token equal to an article number after separator
    folding, or a run of tokens reproducing a spaced number's own token
    boundaries (so '100 16 GGG40' never joins into 'AK-100-16-GGG40').
    Near: one edit/transposition away from exactly ONE article number
    (dense sequential catalogs put an 8-digit typo next to several —
    then it identifies nothing and is not proposed)."""
    idx = index if index is not None else build_article_index(products)
    spans = _text_token_spans(text)
    tokens = [t for t, _, _ in spans]
    exact, near, seen, seen_near = [], [], set(), set()
    for i, token in enumerate(tokens):
        if _NOT_ARTICLE_RE.match(token):
            continue
        parts = token.split("/")
        if len(parts) > 1 and all(
                len(normalize_article_no(p)) < ARTNO_MIN_LEN for p in parts):
            continue    # "1.4404/1.4408", "PN 10/16": a list of values
        key = normalize_article_no(token)
        # the written number exists as it stands: a cued join with the
        # digits after it is never preferred over it
        cued = (_after_cue(tokens, i)
                and not (_article_eligible(key) and idx.single.get(key)))
        for n in (3, 2):              # spaced article numbers, longest first
            window = tokens[i:i + n]
            if len(window) != n:
                continue
            tup = tuple(normalize_article_no(t) for t in window)
            # the catalog's OWN spacing reproduced (spaces only, as the
            # catalog writes it) — or, after a cue, digit groups that can
            # be groups of one number (_cued_join)
            multi_ids = (idx.multi.get(tup, [])
                         if _spaced_only(text, spans, i, n) else [])
            joined = _cued_join(text, spans, i, n, tup) if cued else None
            joined_ids = idx.single.get(joined, []) if joined else []
            found = [products[pos] for pos in multi_ids + joined_ids]
            for product in found:
                if product["id"] not in seen:
                    seen.add(product["id"])
                    exact.append((" ".join(window), product))
            if found:
                break
        if not _article_eligible(key):
            continue
        hit_ids = idx.single.get(key, [])
        for pos in hit_ids:
            product = products[pos]
            if product["id"] not in seen:
                seen.add(product["id"])
                exact.append((token, product))
        if hit_ids:
            continue
        pool = [k for n in (len(key) - 1, len(key), len(key) + 1)
                for k in idx.by_len.get(n, ())]
        close = process.extract(key, pool, scorer=OSA.distance,
                                score_cutoff=1, limit=None)
        close_keys = sorted({k for k, dist, _ in close if dist == 1})
        close_products = [products[pos] for k in close_keys
                          for pos in idx.single.get(k, [])]
        if len(close_products) == 1:
            candidate = close_products[0]
            cid = candidate["id"]
            if cid not in seen and cid not in seen_near:
                seen_near.add(cid)
                near.append((token, candidate))
    return exact, near


def identified_by_article(text: str | None, products: list, *,
                          index: ArticleIndex | None = None) -> dict | None:
    """The ONE catalog product an exact article number in the text names,
    or None (no number, or several). Used by the gap stage: a position the
    customer identified by article number is not asked for DN/PN/
    Werkstoff — its specs are the article's (asking would be over-asking;
    contradictions are the matcher's to open)."""
    if not text or not products:
        return None
    exact, _ = _article_hits(text, products, index=index)
    return exact[0][1] if len(exact) == 1 else None


def _contradictions(position: dict, product: dict) -> list[str]:
    specs = position.get("specs") or {}
    family = position.get("product_family")
    attrs = product.get("attributes") or {}
    out = []
    if family and product.get("product_family") \
            and product["product_family"] != family:
        out.append(f"Familie {family} (Artikel: "
                   f"{product['product_family']})")
    for a in CORE_ATTRS + SOFT_ATTRS:
        value, product_value = specs.get(a), attrs.get(a)
        if value is None or product_value is None:
            continue
        if not _value_matches(value, product_value,
                              a in CONJUNCTIVE_LIST_ATTRS):
            label = _ATTR_LABEL[a]
            out.append(f"{label} {_fmt_attr(value)} (Artikel: {label} "
                       f"{_fmt_attr(product_value)})")
    return out


def _confirmations(position: dict, product: dict) -> list[str]:
    specs = position.get("specs") or {}
    attrs = product.get("attributes") or {}
    return [f"{a}={_fmt_attr(attrs[a])} ✓" for a in CORE_ATTRS + SOFT_ATTRS
            if specs.get(a) is not None and attrs.get(a) is not None]


@dataclass(frozen=True)
class ArticleResult:
    decisive: Candidate | None = None       # exact, unique, consistent
    leading: tuple = ()                     # exact but open -> ranked first
    trailing: tuple = ()                    # near-miss proposals
    excluded: tuple = ()
    conflict: str | None = None             # blocks any other auto-choice


def _article_layer(position: dict, products: list,
                   rules: MatchingRules, *,
                   index: ArticleIndex | None = None) -> ArticleResult:
    text = position.get("free_text")
    if not text or not products:
        return ArticleResult()
    exact, near = _article_hits(text, products, index=index)
    specs = position.get("specs") or {}
    # the uncertain-reading guard holds here too: the contradiction and
    # temperature checks below compare the stated readings, so a reading
    # below threshold ('max. 1?0 °C' read as 110) cannot carry the choice
    # — the article's T-max 'passing' it proves nothing
    uncertain = _uncertain_relevant(position)
    if exact:
        ambiguous = len(exact) > 1
        leading, excluded = [], []
        for _written, product in exact:
            contra = _contradictions(position, product)
            verdict = _temperature_check(specs, product, rules)
            head = f"Artikelnummer {product['article_no']} exakt"
            if verdict is not None and verdict.status == "excluded":
                excluded.append(Candidate(
                    product_id=product["id"],
                    article_no=product["article_no"], score=0.0,
                    layer=EXCLUDED_LAYER,
                    reasoning=f"ausgeschlossen: {verdict.text}  {head}, "
                              f"passt nicht zur genannten Temperatur"))
                continue
            parts = [head + (" ✓" if not contra else "")]
            if contra:
                parts[0] += f", passt nicht zu {', '.join(contra)} ✗"
            else:
                parts += _confirmations(position, product)
            if verdict is not None and verdict.text:
                parts.append(verdict.text)
            blocked = (contra or ambiguous or uncertain
                       or (verdict is not None and verdict.status != "ok"))
            if not blocked:
                return ArticleResult(decisive=Candidate(
                    product_id=product["id"],
                    article_no=product["article_no"], score=1.0,
                    layer=ARTICLE_LAYER, reasoning="  ".join(parts),
                    chosen=True))
            note = "Auswahl offen"
            if ambiguous:
                note = (f"{len(exact)} Artikelnummern im Text — "
                        f"Auswahl offen")
            if uncertain:
                note += f" — {_fmt_uncertain(uncertain)}"
            leading.append(Candidate(
                product_id=product["id"], article_no=product["article_no"],
                score=1.0, layer=ARTICLE_LAYER,
                reasoning="  ".join(parts) + f"  ({note})"))
        return ArticleResult(
            leading=tuple(leading), excluded=tuple(excluded),
            conflict="Artikelnummer im Text weicht ab")
    trailing, excluded = [], []
    for written, product in near:
        # shown even when it contradicts a stated attribute: the text
        # holds an article-like number close to THIS product, and a human
        # should see that disagreement rather than have it filtered away
        contra = _contradictions(position, product)
        verdict = _temperature_check(specs, product, rules)
        reason = (f"Artikelnummer ähnlich: „{written}“ ↔ "
                  f"{product['article_no']} (Tippfehler?)"
                  + (f", passt nicht zu {', '.join(contra)} ✗"
                     if contra else "") + " — Auswahl offen")
        if verdict is not None and verdict.status == "excluded":
            excluded.append(Candidate(
                product_id=product["id"], article_no=product["article_no"],
                score=0.0, layer=EXCLUDED_LAYER,
                reasoning=f"ausgeschlossen: {verdict.text}  {reason}"))
            continue
        if verdict is not None and verdict.text:
            reason += f"  {verdict.text}"
        trailing.append(Candidate(
            product_id=product["id"], article_no=product["article_no"],
            score=0.5, layer=ARTICLE_LAYER, reasoning=reason))
    return ArticleResult(trailing=tuple(trailing), excluded=tuple(excluded))


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------

LAYER_PIPELINE = (_attribute_layer, _fuzzy_layer)
# semantic layer slots in here when qualified: (_attribute_layer,
# _fuzzy_layer, _semantic_layer) — same signature, no other changes.


def _open(candidate: Candidate, reason: str) -> Candidate:
    """A pipeline choice overruled by conflicting article-number evidence:
    same candidate, not chosen, the reason appended at creation time."""
    if not candidate.chosen:
        return candidate
    return Candidate(candidate.product_id, candidate.article_no,
                     candidate.score, candidate.layer,
                     f"{candidate.reasoning}  ({reason} — Auswahl offen)",
                     chosen=False)


def match_position(position: dict, products: list,
                   rules: MatchingRules | None = None, *,
                   index: ArticleIndex | None = None) -> PositionMatch:
    """Article numbers first (the customer's most explicit statement),
    then the layer pipeline: first layer that produces candidates wins;
    later layers are fallbacks, not mixers — an exact attribute hit must
    never compete with a fuzzy guess. Excluded products are carried to
    the end of the list from every layer, never dropped."""
    rules = load_matching_rules() if rules is None else rules
    article = _article_layer(position, products, rules, index=index)
    if article.decisive is not None:
        return PositionMatch(position["line_no"], [article.decisive])

    found, excluded = [], list(article.excluded)
    for layer in LAYER_PIPELINE:
        candidates = layer(position, products, rules)
        excluded += [c for c in candidates if c.layer == EXCLUDED_LAYER]
        found = [c for c in candidates if c.layer != EXCLUDED_LAYER]
        # excluded hits count as the layer's answer: "the exact product
        # exists but is not rated for it" must not be drowned in fuzzy
        # proposals of other sizes
        if candidates:
            break

    chosen = next((c for c in found if c.chosen), None)
    trailing = list(article.trailing)
    conflict = article.conflict
    if chosen is not None and trailing:
        if any(c.product_id == chosen.product_id for c in trailing):
            trailing = [c for c in trailing
                        if c.product_id != chosen.product_id]
        else:
            conflict = "Artikelnummer ähnlich zu anderem Artikel"
    if conflict:
        found = [_open(c, conflict) for c in found]
    # a near-miss naming a member of an open ATTRIBUTE set is told on that
    # member (the attribute evidence stays primary); against fuzzy
    # proposals it outranks them — a typo'd article number says more
    # than a text ratio
    if found and found[0].layer == "attribute" and trailing:
        near = {c.product_id: c for c in trailing}
        found = [c if c.product_id not in near else Candidate(
                     c.product_id, c.article_no, c.score, c.layer,
                     f"{c.reasoning}  · {near[c.product_id].reasoning}",
                     c.chosen) for c in found]
        trailing = [c for c in trailing
                    if c.product_id not in {f.product_id for f in found}]
        sequence = (*article.leading, *found, *trailing, *excluded)
    else:
        sequence = (*article.leading, *trailing, *found, *excluded)

    ordered, seen = [], set()
    for candidate in sequence:
        if candidate.product_id in seen:
            continue
        seen.add(candidate.product_id)
        ordered.append(candidate)
    return PositionMatch(position["line_no"], ordered)

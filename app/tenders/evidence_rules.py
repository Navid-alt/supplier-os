"""Pure, DB-free demand parsing, classification, Stichtag, and validity rules.

Separated from ``app/tenders/evidence.py`` (matching orchestration and DB
persistence) so every deterministic parsing and validity rule can be read and
tested without SQLAlchemy or ORM dependencies.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from app.normalization import fold_text
from app.time_utils import vienna_day_iso as _day

if TYPE_CHECKING:
    from app.models import EvidenceItem

# ------------------------------------------------- demand vocabulary

# eForms code -> evidence kind (exact, checked first)
CODE_KINDS = {
    "slc-stand-ins": "versicherung",
    "slc-suit-reg-trade": "registrierung",
    "slc-suit-reg-prof": "registrierung",
    "slc-suit-auth-mbrshp": "registrierung",
    "slc-sche-qu-cert-indep": "zertifikat",
    "slc-sche-env-cert-indep": "zertifikat",
    "slc-abil-mgmt-qual": "zertifikat",
    "slc-abil-mgmt-env": "zertifikat",
    "slc-abil-ref-supply": "referenz",
    "slc-abil-ref-work": "referenz",
    "slc-abil-ref-services": "referenz",
}

# Codes whose subject is fixed by the code itself — the designators an
# evidence row must carry before gedeckt is considered.
CODE_DESIGNATORS = {
    "slc-sche-qu-cert-indep": ("9001", "qualitaet"),
    "slc-abil-mgmt-qual": ("9001", "qualitaet"),
    "slc-sche-env-cert-indep": ("14001", "umweltmanagement", "emas"),
    "slc-abil-mgmt-env": ("14001", "umweltmanagement", "emas"),
    "slc-suit-reg-trade": ("handelsregister", "firmenbuch",
                           "gewerberegister"),
    "slc-suit-reg-prof": ("berufsregister",),
    "slc-suit-auth-mbrshp": ("mitgliedschaft", "genehmigung", "kammer"),
}

# Folded token -> (kind, designators). First hit wins, specific before generic.
TOKEN_KINDS = (
    ("handelsregisterauszug", "registrierung", ("handelsregister",)),
    ("firmenbuchauszug", "registrierung", ("firmenbuch",)),
    ("gewerbeberechtigung", "registrierung", ("gewerbe",)),
    ("gisa-auszug", "registrierung", ("gisa", "gewerbe")),
    ("berufsregister", "registrierung", ("berufsregister",)),
    ("praequalifi", "registrierung", ("praequalifi", "avpq", "pq")),
    ("präqualifi", "registrierung", ("praequalifi", "avpq", "pq")),
    ("avpq", "registrierung", ("avpq",)),
    ("haftpflichtversicherung", "versicherung", ("haftpflicht",)),
    ("haftpflicht", "versicherung", ("haftpflicht",)),
    ("iso 14001", "zertifikat", ("14001", "umweltmanagement")),
    ("iso14001", "zertifikat", ("14001", "umweltmanagement")),
    ("umweltmanagement", "zertifikat", ("14001", "umweltmanagement", "emas")),
    ("iso 9001", "zertifikat", ("9001",)),
    ("iso9001", "zertifikat", ("9001",)),
    ("qualitaetsmanagement", "zertifikat", ("9001", "qualitaet")),
    ("referenz", "referenz", ()),
    # Declaration topics before generic 'eigenerklaerung' token
    ("strafregister", "eigenerklaerung", ("strafregister",)),
    ("rueckstandsbescheinigung", "eigenerklaerung",
     ("rueckstand", "sozialversicherung")),
    ("123 und 124 gwb", "eigenerklaerung", ("123", "124", "gwb")),
    ("123, 124 gwb", "eigenerklaerung", ("123", "124", "gwb")),
    ("833/2014", "eigenerklaerung", ("833/2014", "russland")),
    ("milog", "eigenerklaerung", ("milog", "mindestlohn")),
    ("tariftreue", "eigenerklaerung", ("tariftreue",)),
    ("mindestlohn", "eigenerklaerung", ("milog", "mindestlohn")),
    ("eigenerklaerung", "eigenerklaerung", ()),
)

# Product-side cert tokens -> cert name carried by manufacturer-cert rows
PRODUCT_CERT_TOKENS = (
    ("dvgw", "DVGW"),
    ("oevgw", "ÖVGW"),
    ("övgw", "ÖVGW"),
    ("ua-kennzeichen", "ÜA"),
    ("üa-kennzeichen", "ÜA"),
    ("gsk", "GSK"),
    ("ktw", "KTW"),
    ("uba", "UBA"),
)

TURNOVER_CODES = ("slc-stand-to-gen", "slc-stand-to-spec",
                  "slc-stand-to-avg", "slc-stand-to-spec-avg")

# ------------------------------------------------- demand parsers

_FRESHNESS_RE = re.compile(
    r"(?:nicht\s+(?:aelter|älter)\s+als|(?:juenger|jünger)\s+als|"
    r"(?:hoechstens|höchstens)|"
    r"(?:aus\s+|in\s+)?den\s+letzten|der\s+letzten)\s+(\w+)\s*"
    r"\(?\d*\)?\s*(monate?n?|wochen?|tage?n?|jahre?n?)", re.I)

_NUMBER_WORDS = {
    "ein": 1, "einem": 1, "eine": 1, "zwei": 2, "drei": 3, "vier": 4,
    "fuenf": 5, "fünf": 5, "sechs": 6, "neun": 9, "zwoelf": 12,
    "zwölf": 12,
}

_FRESHNESS_HINT_RE = re.compile(
    r"nicht\s+(?:aelter|älter)\s+als|(?:juenger|jünger)\s+als|"
    r"(?:hoechstens|höchstens)\s+\w+\s*(?:monat|woche|tag|jahr)|"
    r"aktuell\w*|(?:neueren|neuesten|j(?:ue|ü)ngsten)\s+datums|"
    r"(?:den|der)\s+letzten\s+\w+\s*(?:monat|woche|tag|jahr)", re.I)

_AMOUNT_POST_RE = re.compile(
    r"(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?)\s*"
    r"(mio\.?|million(?:en)?|teur|t€)?\s*(?:eur|euro|€)", re.I)
_AMOUNT_PRE_RE = re.compile(
    r"(?:eur|euro|€)\s*(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?)"
    r"\s*(mio\.?|million(?:en)?)?", re.I)
_AMOUNT_MIO_RE = re.compile(
    r"(\d+(?:,\d+)?)\s*(mio\.?|million(?:en)?)(?!\s*(?:eur|euro|€))",
    re.I)
_AMOUNT_TEUR_RE = re.compile(
    r"(\d{1,3}(?:\.\d{3})+|\d+(?:,\d+)?)\s*(?:teur|t€)", re.I)
_AMOUNT_HINT_RE = re.compile(
    r"deckungssumme|deckung|versicherungssumme|angemessene[rn]?\s+h(?:ö|oe)he",
    re.I)

_MIN_DIM_RE = re.compile(
    r"(dn|pn)\s*(?:≥|>=|groesser|größer|mindestens|min\.?)\s*(\d{1,4})",
    re.I)
_MIN_DIM_PRE_RE = re.compile(
    r"(?:≥|>=|groesser|größer|mindestens|min\.?)\s*(dn|pn)\s*(\d{1,4})",
    re.I)

_REF_COUNT_RE = re.compile(
    r"(?:mindestens|min\.?|zumindest|wenigstens)\s+(\w+)\s*"
    r"(?:\(\d+\)\s*)?(?:geeignete\s+|vergleichbare\s+)?referenz", re.I)

_DGRL_RE = re.compile(
    r"druckgeraeterichtlinie|druckgeraete-richtlinie|\bdgrl\b|2014/68|"
    r"97/23/eg|pressure equipment directive|\bped\b|"
    r"druckgeraeteverordnung")
_WATER_RE = re.compile(r"wasser(?!stoff)")
_NOT_WATER_RE = re.compile(
    r"gas|dampf|heisswasser|fernwaerme|wasserstoff|druckluft|oel\b|"
    r"heizoel|kraftstoff|saeure|lauge|ammoniak|sauerstoff|chemikal|"
    r"kaeltemittel")
_TEMP_RE = re.compile(r"(\d{2,3})\s*(?:°\s*c\b|grad\b)")
_DN_RE = re.compile(
    r"\bdn\s*(\d{2,4})\b(?:\s*(?:-|–|bis)\s*(?:dn\s*)?(\d{2,4})\b)?")
_PN_RE = re.compile(r"\bpn\s*(\d{1,3})\b(?:\s*/\s*(?:pn\s*)?(\d{1,3})\b)?")

DGRL_SEP_CERTS = ("SEP", "DGRL Art. 4 Abs. 3", "gute Ingenieurpraxis")


def parse_freshness(text: str) -> timedelta | None:
    """'nicht älter als drei Monate' / 'jünger als 6 Monate' /
    'höchstens 3 Jahre' -> timedelta."""
    match = _FRESHNESS_RE.search(text or "")
    if not match:
        return None
    raw, unit = match.group(1).lower(), match.group(2).lower()
    number = _NUMBER_WORDS.get(raw)
    if number is None:
        try:
            number = int(raw)
        except ValueError:
            return None
    if not 0 < number <= 60:
        return None
    if unit.startswith("monat"):
        return timedelta(days=number * 30)
    if unit.startswith("woche"):
        return timedelta(days=number * 7)
    if unit.startswith("jahr"):
        return timedelta(days=number * 365)
    return timedelta(days=number)


def has_freshness_hint(text: str) -> bool:
    return bool(_FRESHNESS_HINT_RE.search(text or ""))


def _to_eur(raw: str, scale: str) -> int | None:
    try:
        value = float(raw.replace(".", "").replace(",", "."))
    except ValueError:
        return None
    scale = (scale or "").lower()
    if scale.startswith(("mio", "million")):
        value *= 1_000_000
    elif scale in ("teur", "t€"):
        value *= 1_000
    return int(value)


def parse_amounts_eur(text: str) -> list[int]:
    """Demanded EUR amounts, largest first, across German notations."""
    amounts = []
    text = text or ""
    for raw, scale in _AMOUNT_POST_RE.findall(text):
        value = _to_eur(raw, scale)
        if value is not None and value >= 1000:
            amounts.append(value)
    for raw, scale in _AMOUNT_PRE_RE.findall(text):
        value = _to_eur(raw, scale)
        if value is not None and value >= 1000:
            amounts.append(value)
    for raw in _AMOUNT_TEUR_RE.findall(text):
        value = _to_eur(raw, "teur")
        if value is not None and value >= 1000:
            amounts.append(value)
    for raw, scale in _AMOUNT_MIO_RE.findall(text):
        value = _to_eur(raw, scale)
        if value is not None and value >= 1000:
            amounts.append(value)
    return sorted(set(amounts), reverse=True)


def has_amount_hint(text: str) -> bool:
    return bool(_AMOUNT_HINT_RE.search(text or ""))


def parse_min_dimensions(text: str) -> dict:
    """'PN ≥ 16 und DN ≥ 300' -> {'pn': 16, 'dn': 300}."""
    out: dict = {}
    for regex in (_MIN_DIM_RE, _MIN_DIM_PRE_RE):
        for dim, value in regex.findall(text or ""):
            key = dim.lower()
            if key not in out:
                out[key] = int(value)
    return out


def parse_reference_count(text: str) -> int:
    """'mindestens drei Referenzen' -> 3."""
    match = _REF_COUNT_RE.search(text or "")
    if not match:
        return 1
    raw = match.group(1).lower()
    number = _NUMBER_WORDS.get(raw)
    if number is None:
        try:
            number = int(raw)
        except ValueError:
            return 1
    return number if 0 < number <= 20 else 1


def demands_dgrl(text: str) -> bool:
    return bool(_DGRL_RE.search(fold_text(text)))


# ------------------------------------------------- classification & validity

def _item_folded(item: EvidenceItem) -> str:
    parts = [item.title or "", item.issuer or ""]
    parts.extend(sorted(map(str, (item.attributes or {}).values())))
    return fold_text(" ".join(parts))


def _subject_covers(item: EvidenceItem, designators: tuple) -> bool:
    """The demanded designator must appear on the evidence row."""
    if not designators:
        return False
    folded = _item_folded(item)
    return any(fold_text(d) in folded for d in designators)


@dataclass
class EvidenceMatch:
    status: str                  # gedeckt | beschaffbar | fehlt | unklar
    reasons: str
    evidence_id: uuid.UUID | None = None


@dataclass
class MatchSummary:
    gedeckt: int = 0
    beschaffbar: int = 0
    fehlt: int = 0
    unklar: int = 0
    rows: list = field(default_factory=list)
    demo: int = 0           # rows resting on DEMO evidence (fictional)


def _kind_for(criterion) -> tuple[str | None, str | None, tuple]:
    """(evidence kind, product-cert name, subject designators)."""
    if criterion.code in CODE_KINDS:
        kind = CODE_KINDS[criterion.code]
        designators = CODE_DESIGNATORS.get(criterion.code, ())
        if not designators:
            folded = fold_text(f"{criterion.verbatim_quote or ''} "
                               f"{criterion.description or ''}")
            for token, token_kind, token_designators in TOKEN_KINDS:
                if token_kind == kind and fold_text(token) in folded:
                    designators = token_designators
                    break
        return kind, None, designators
    folded = fold_text(f"{criterion.verbatim_quote or ''} "
                       f"{criterion.description or ''}")
    if criterion.binds == "product":
        for token, cert in PRODUCT_CERT_TOKENS:
            if fold_text(token) in folded:
                return "hersteller-zertifikat", cert, (cert,)
        return None, None, ()
    for token, kind, designators in TOKEN_KINDS:
        if fold_text(token) in folded:
            return kind, None, designators
    if criterion.family == "ausschluss":
        return "eigenerklaerung", None, ()
    return None, None, ()


def demanded_kinds(criterion) -> set[str]:
    """Every evidence kind the criterion text names (all token hits, the
    code's kind and the kind _kind_for decided)."""
    folded = fold_text(f"{criterion.verbatim_quote or ''} "
                       f"{criterion.description or ''}")
    kinds = {kind for token, kind, _ in TOKEN_KINDS
             if fold_text(token) in folded}
    decided, _, _ = _kind_for(criterion)
    if decided is not None:
        kinds.add(decided)
    return kinds


FRIST_LABELS = {"teilnahme": "Teilnahmeantragsfrist",
                "angebot": "Angebotsfrist"}


@dataclass(frozen=True)
class Stichtag:
    """The instant a Nachweis must still hold."""
    now: datetime
    at: datetime | None = None
    label: str = "Abgabefrist"
    note: str = ""
    closed: datetime | None = None


def stichtag_for(now: datetime, deadline: datetime | None = None,
                 deadline_kind: str | None = None,
                 label: str | None = None, *,
                 provably_last: bool = True) -> Stichtag:
    label = (
        label
        or (FRIST_LABELS.get(deadline_kind) if deadline_kind else None)
        or "Abgabefrist"
    )
    if deadline is None:
        return Stichtag(now=now, label=label,
                        note=f"{label} unbekannt — Gültigkeit nur zum "
                             f"Abgleich am {_day(now)} geprüft")
    if deadline <= now and not provably_last:
        return Stichtag(now=now, label=label,
                        note=f"{label} {_day(deadline)} abgelaufen, eine "
                             f"weitere Frist ist nicht ausgeschlossen — "
                             f"Gültigkeit zum Abgleich am {_day(now)} "
                             f"geprüft")
    if deadline <= now:
        return Stichtag(now=now, label=label, closed=deadline,
                        note=f"{label} {_day(deadline)} abgelaufen — "
                             f"Gültigkeit zu dieser Frist geprüft "
                             f"(Abgleich am {_day(now)})")
    return Stichtag(now=now, at=deadline, label=label)


def procedure_stichtag(procedure, now: datetime) -> Stichtag:
    """The Stichtag of a procedure: its LATEST door."""
    deadline = procedure.deadline
    latest = getattr(procedure, "deadline_latest", None)
    provably_last = not getattr(procedure, "deadline_anomaly", None)
    if latest is not None and (deadline is None or latest > deadline):
        label = FRIST_LABELS.get(procedure.deadline_kind, "Abgabefrist")
        return stichtag_for(now, latest, label=f"{label} des letzten Loses",
                            provably_last=provably_last)
    return stichtag_for(now, deadline, procedure.deadline_kind,
                        provably_last=provably_last)


@dataclass(frozen=True)
class Validity:
    state: str        # ok | invalid | until-deadline
    reason: str


def _check_validity(item: EvidenceItem, stichtag: Stichtag,
                    freshness: timedelta | None) -> Validity:
    now = stichtag.closed or stichtag.now
    where = (f", zur {stichtag.label} {_day(stichtag.closed)}"
             if stichtag.closed is not None else "")
    if item.valid_from is not None and item.valid_from > now:
        return Validity("invalid", f"noch nicht gültig (ab "
                                   f"{item.valid_from.date().isoformat()})"
                                   f"{where}")
    if item.valid_until is not None and item.valid_until < now:
        return Validity("invalid", f"abgelaufen seit "
                                   f"{item.valid_until.date().isoformat()}"
                                   f"{where}")
    if freshness is not None:
        if item.issued_at is None:
            return Validity("invalid", "Frische gefordert, "
                                       "Ausstellungsdatum nicht erfasst")
        if item.issued_at < now - freshness:
            return Validity("invalid", f"zu alt (ausgestellt "
                                       f"{item.issued_at.date().isoformat()})"
                                       f"{where}")
    at = stichtag.at
    if at is not None:
        if item.valid_until is not None and item.valid_until < at:
            return Validity(
                "until-deadline",
                f"läuft am {_day(item.valid_until)} ab, vor der "
                f"{stichtag.label} {_day(at)} — Erneuerung nötig")
        if freshness is not None and item.issued_at is not None \
                and item.issued_at < at - freshness:
            return Validity(
                "until-deadline",
                f"zur {stichtag.label} {_day(at)} älter als gefordert "
                f"(ausgestellt {_day(item.issued_at)}) — vor Abgabe neu "
                f"anfordern")
    return Validity("ok", "gültig")

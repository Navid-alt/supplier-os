"""Deterministic niche-relevance scoring for tender notices (T1).

Measured reality this encodes (live TED counts, 2026-08-01): 59% of raw
CPV hits in our product families are noise — fire trucks carry pump CPVs,
research institutes buy vacuum pumps, hospitals buy milk pumps. CPV alone
cannot decide relevance; contract nature, the buyer's sector, and the
German title all carry signal.

Rules, not a model: every notice gets a score in [0, 1] plus a
creation-time reasons string (matcher-reasoning philosophy — written
once, auditable forever, never regenerated). Nothing is filtered out:
callers store EVERY notice with its score; `relevant` is a flag, not a
gate. Keyword sets are the valve-niche default; they become per-customer
configuration when the desk is sold.

Inputs are canonical: parsers map each source's vocabulary to
contract_nature in {supplies, works, services} and pass the title
verbatim. Scoring folds umlauts so keyword lists stay ascii.
"""

from dataclasses import dataclass

# CPV family prefix -> German label for the reasons string
CPV_FAMILY_LABELS = {
    "4212": "Pumpen",
    "4213": "Armaturen",
    "4416": "Rohre/Formstücke",
}

# eForms buyer main-activity values of Sektorenauftraggeber whose network
# materials are exactly our niche (water/energy utilities). Matched as
# substrings against the source's activity value.
UTILITY_ACTIVITIES = ("water", "gas-heat", "electricity", "gas-oil",
                      "wasser", "energie")

# Folded (ae/oe/ue/ss) lowercase substrings.
POSITIVE_TITLE_TERMS = (
    "armatur", "schieber", "absperr", "hydrant", "formstueck",
    "kugelhahn", "druckminder", "rueckschlag", "regelventil",
    "sicherheitsventil", "ventil", "klappe", "flansch", "muffe",
    "fitting", "kondensatableiter", "schmutzfaenger", "pressfitting",
    "einbaugarnitur", "systemtrenner", "pumpe", "rohr",
)
NOISE_TITLE_TERMS = (
    "feuerwehr", "loeschfahrzeug", "drehleiter", "fahrzeug",
    "labor", "vakuum", "medizin", "milchpumpe", "insulin", "infusion",
    # compounds put a word between 'milch' and 'pumpe': a real LKH tender
    # "Muttermilchabsaugpumpen und Abpumpsets" slipped past 'milchpumpe'
    # and read as relevant on its 'pumpe' title evidence
    "muttermilch", "absaugpump",
    "waermepumpe", "aufzug", "rohrleitungsbau", "rohrbau",
)


@dataclass(frozen=True)
class Relevance:
    score: float
    reasons: str
    relevant: bool


def _fold(text: str) -> str:
    return (text.lower().replace("ß", "ss").replace("ä", "ae")
            .replace("ö", "oe").replace("ü", "ue"))


def score_notice(title: str | None, cpv_codes: list, contract_nature: str | None,
                 buyer_main_activity: str | None, *,
                 cpv_families: tuple = tuple(CPV_FAMILY_LABELS),
                 threshold: float = 0.5) -> Relevance:
    score = 0.0
    reasons: list[str] = []

    hit_family = None
    hit_code = None
    for code in cpv_codes or []:
        for family in cpv_families:
            if str(code).startswith(family):
                hit_family, hit_code = family, str(code)
                break
        if hit_family:
            break
    if hit_family:
        label = CPV_FAMILY_LABELS.get(hit_family, hit_family)
        score += 0.4
        reasons.append(f"CPV {hit_code} ({label}) ✓")
    else:
        reasons.append("keine Nischen-CPV ✗")

    if contract_nature == "supplies":
        score += 0.2
        reasons.append("Lieferleistung ✓")
    elif contract_nature in ("works", "services"):
        score -= 0.2
        reasons.append("Bau-/Dienstleistung ✗")

    activity = _fold(buyer_main_activity or "")
    if activity and any(u in activity for u in UTILITY_ACTIVITIES):
        score += 0.2
        reasons.append(f"Sektorenauftraggeber ({buyer_main_activity}) ✓")

    folded_title = _fold(title or "")
    positive = next((t for t in POSITIVE_TITLE_TERMS if t in folded_title),
                    None)
    noise = next((t for t in NOISE_TITLE_TERMS if t in folded_title), None)
    # A firing noise term disqualifies the title as positive evidence —
    # in "Vakuumpumpen" the positive substring "pumpe" IS the noise word;
    # the two must never offset each other into a pass.
    if noise:
        score -= 0.3
        reasons.append(f"Titel: „{noise}“ ✗ Störbegriff")
    elif positive:
        score += 0.2
        reasons.append(f"Titel: „{positive}“ ✓")

    score = round(min(1.0, max(0.0, score)), 3)
    return Relevance(score=score, reasons=" · ".join(reasons),
                     relevant=score >= threshold)

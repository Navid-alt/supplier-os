"""Criterion→evidence matcher (T5c, ratified 2026-08-07; adversarially
review-hardened same day).

STRICTLY deterministic — reliability guarantees are encoded
here as three properties, each pinned by test:

  1. CONSISTENT: identical inputs produce identical rows. No wall-clock
     inside the decision (now is injected), no dict-order dependence
     (evidence iterates sorted by created_at then id), no randomness.
  2. gedeckt IS NEVER WRONG: the forbidden error class. gedeckt requires
     a concrete evidence row that satisfies EVERY machine-checkable
     demand — kind AND SUBJECT (the demanded designator must appear on
     the evidence row: an ISO 9001 cert never covers an ISO 14001
     demand), validity window (incl. valid_from in the FUTURE),
     freshness, amounts, reference attributes. Anything demanded but
     unverifiable caps the status at 'unklar' — that applies to
     unparseable Deckungssummen and unparseable freshness wordings
     alike (hint detected, grammar failed -> unklar, never gedeckt).
  3. EXPLAINED: every row carries German creation-time reasons naming
     what was checked and what decided (matcher-reasoning philosophy).

Status vocabulary (ratified): gedeckt (valid evidence on file) >
beschaffbar (producible: Eigenerklärung template gated on a profile
fact, or a manufacturer cert-pack) > unklar (human judgment or missing
machine-checkable facts) > fehlt (demanded, not on file, not
producible). The LLM has NO role here — T5 adds no LLM call point.

STICHTAG (E1): validity and freshness must hold AT THE PROCEDURE'S
DEADLINE, not only today. A certificate valid today but expiring before
the deadline, or an extract fresh today but too old by then, is never
gedeckt: it is beschaffbar with the renewal named (references: unklar —
a reference cannot be renewed, and whether the recency window counts
back from the deadline is the tender's call). Legal anchor for AT: the
Eignung must exist at the latest at the Angebotsöffnung (offenes
Verfahren) or at the end of the Teilnahmeantragsfrist (two-stage) —
§ 79 Abs. 1 BVergG 2018, verified on RIS 2026-09-25 in both the version
before and after BGBl. I Nr. 8/2026
(https://www.ris.bka.gv.at/NormDokument.wxe?Abfrage=Bundesnormen&Gesetzesnummer=20010295&Paragraf=79).
The procedure's deadlines are that stage's deadlines (deadline_kind
angebot|teilnahme). A multi-lot procedure stores two: `deadline` (the
earliest lot, the act-by date) and `deadline_latest` (the last lot).
The Stichtag is the LATEST door still to be met (procedure_stichtag):
a bid on the later lot needs the Nachweis valid at that lot's deadline,
and validity at the latest door implies validity at every earlier one —
the strictest choice is the only one that keeps gedeckt never wrong
across lots. Unknown deadline: checked at the match time, and every
gedeckt row says so. Every deadline passed: checked AT the last one —
that is the instant the bid was due, and re-checking at 'today' turned
a package valid at the deadline into 'fehlt' (and withdrew its sign-off)
the day a certificate ran out afterwards; with a deadline anomaly (an
undatable further door) today stays the stricter check.

A match run is only as current as the Stichtag it was checked for:
when the procedure's deadlines move (Fristerstreckung, a corrected
date), or the library/time turned a stored status, refresh_coverage
writes a new run (assess calls it on every deadline change and in the
daily re-assessment) — a stored gedeckt is never carried past the
instant it was checked for.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select

from app.models import CriterionEvidence, EvidenceItem
from app.normalization import fold_text
from app.tenders.assess import authoritative_criteria  # noqa: F401
from app.tenders.evidence_rules import (  # noqa: F401 — re-exported for callers
    _AMOUNT_HINT_RE,
    _AMOUNT_MIO_RE,
    _AMOUNT_POST_RE,
    _AMOUNT_PRE_RE,
    _AMOUNT_TEUR_RE,
    _DGRL_RE,
    _DN_RE,
    _FRESHNESS_HINT_RE,
    _FRESHNESS_RE,
    _MIN_DIM_PRE_RE,
    _MIN_DIM_RE,
    _NOT_WATER_RE,
    _NUMBER_WORDS,
    _PN_RE,
    _REF_COUNT_RE,
    _TEMP_RE,
    _WATER_RE,
    CODE_DESIGNATORS,
    CODE_KINDS,
    DGRL_SEP_CERTS,
    FRIST_LABELS,
    PRODUCT_CERT_TOKENS,
    TOKEN_KINDS,
    TURNOVER_CODES,
    EvidenceMatch,
    MatchSummary,
    Stichtag,
    Validity,
    _check_validity,
    _item_folded,
    _kind_for,
    _subject_covers,
    _to_eur,
    demanded_kinds,
    demands_dgrl,
    has_amount_hint,
    has_freshness_hint,
    parse_amounts_eur,
    parse_freshness,
    parse_min_dimensions,
    parse_reference_count,
    procedure_stichtag,
    stichtag_for,
)
from app.time_utils import vienna_day_iso as _day

ACTOR = "worker:tender_evidence"


# ------------------------------------------------- evidence selection

def current_evidence(session) -> list[EvidenceItem]:
    """Unreplaced rows, deterministic order (created_at, id). Expiry is
    NOT filtered here — the matcher checks it per criterion so the
    reason can say 'abgelaufen seit …' instead of hiding the row."""
    replaced = select(EvidenceItem.replaces).where(
        EvidenceItem.replaces.is_not(None))
    rows = session.execute(select(EvidenceItem).where(
        EvidenceItem.id.not_in(replaced),
    ).order_by(EvidenceItem.created_at, EvidenceItem.id)
    ).scalars().all()
    return rows


def _match_reference(criterion_text: str, item: EvidenceItem
                     ) -> tuple[str, str]:
    """Attribute intersection, never similarity. Every demanded,
    machine-readable attribute must be satisfied for gedeckt; a demand
    the reference's attributes cannot answer -> unklar with the gap
    named; a demand the HARVEST itself flagged as ambiguous (DN ranges,
    conflicting PN) -> unklar, never a family-only pass. (family/DN/PN/
    werkstoff come from the SHARED dictionaries.)"""
    from app.tenders.lv import harvest
    demanded = harvest(criterion_text, None)
    attrs = item.attributes or {}
    checks: list[str] = []
    unclear: list[str] = []

    # harvest flags ambiguity with ✗ markers in its reasons — a demand
    # the dictionaries could not pin down is not checkable here
    if "✗" in (demanded.get("reasons") or ""):
        unclear.append("Anforderungsattribute mehrdeutig "
                       f"({demanded['reasons']})")

    family = demanded.get("family")
    if family:
        families = [fold_text(str(f))
                    for f in (attrs.get("families") or [])]
        if fold_text(family) in families:
            checks.append(f"Familie {family} ✓")
        else:
            return "fehlt-attr", f"Familie {family} nicht abgedeckt"
    minimums = parse_min_dimensions(criterion_text)
    specs = demanded.get("specs", {})
    for key in ("dn", "pn"):
        floor = minimums.get(key)
        if floor is None and key in specs and \
                not isinstance(specs[key], list):
            floor = specs[key]
        if floor is None:
            continue
        upper = attrs.get(f"{key}_max")
        if upper is None:
            scalar = attrs.get(key)
            values = scalar if isinstance(scalar, list) else (
                [scalar] if scalar is not None else [])
            numeric = [v for v in values if isinstance(v, (int, float))]
            upper = max(numeric) if numeric else None
        if upper is None:
            unclear.append(f"{key.upper()} {floor} gefordert, in der "
                           f"Referenz nicht erfasst")
        elif not isinstance(upper, (int, float)):
            unclear.append(f"{key.upper()}-Angabe der Referenz nicht "
                           f"numerisch")
        elif upper >= floor:
            checks.append(f"{key.upper()} {upper} ≥ {floor} ✓")
        else:
            return "fehlt-attr", (f"{key.upper()} {upper} unter "
                                  f"gefordertem {floor}")
    werkstoff = specs.get("werkstoff")
    if werkstoff is not None and not isinstance(werkstoff, list):
        have = attrs.get("werkstoff")
        have_list = have if isinstance(have, list) else (
            [have] if have is not None else [])
        folded_have = [fold_text(str(w)) for w in have_list]
        if not folded_have:
            unclear.append(f"Werkstoff {werkstoff} gefordert, in der "
                           f"Referenz nicht erfasst")
        elif fold_text(str(werkstoff)) in folded_have:
            checks.append(f"Werkstoff {werkstoff} ✓")
        else:
            return "fehlt-attr", (f"Werkstoff {werkstoff} nicht "
                                  f"abgedeckt")
    if unclear:
        return "unklar", " · ".join(unclear)
    if not checks:
        return "unklar", ("keine maschinell prüfbaren Attribute in der "
                          "Anforderung — Vergleichbarkeit ist eine "
                          "menschliche Entscheidung")
    return "gedeckt", " · ".join(checks)


def _match_eigenerklaerung(criterion, designators, candidates,
                           profile) -> EvidenceMatch:
    """Topic-linked: a blocked Russia template must not poison the
    MiLoG declaration (review find). A template applies to a demand
    only when its topic matches the demand's designators; topic-less
    templates are generic."""
    def _topic_of(item):
        return fold_text(str((item.attributes or {}).get("topic") or ""))

    def _applies(item):
        topic = _topic_of(item)
        if not topic:
            return True
        return any(fold_text(d) in topic or topic in fold_text(d)
                   for d in designators) if designators else False

    applicable = [c for c in candidates if _applies(c)]
    blocked = next(
        (c for c in applicable
         if (c.attributes or {}).get("profile_fact")
         and profile.get((c.attributes or {}).get("profile_fact"))
         is False), None)
    if blocked is not None:
        fact = (blocked.attributes or {}).get("profile_fact")
        return EvidenceMatch(
            status="fehlt", evidence_id=blocked.id,
            reasons=f"Erklärung nicht abgebbar — Profilfakt "
                    f"'{fact}' verneint")
    template = next(
        (c for c in applicable
         if (c.attributes or {}).get("profile_fact") is None
         or profile.get((c.attributes or {}).get("profile_fact"))
         is True), None)
    if template is not None:
        lead = (template.attributes or {}).get("lead_days", 0)
        return EvidenceMatch(
            status="beschaffbar", evidence_id=template.id,
            reasons=f"Eigenerklärung per Vorlage erstellbar "
                    f"(~{lead} Tag(e) Vorlauf)")
    return EvidenceMatch(
        status="beschaffbar",
        reasons="Eigenerklärung — Standardformular, kurzfristig "
                "erstellbar (keine Vorlage hinterlegt)")


# ------------------------------------------------- DGRL product demands

def _match_dgrl(text: str, context_text: str,
                evidence: list[EvidenceItem]) -> EvidenceMatch:
    folded = fold_text(f"{text} {context_text}")
    hot = any(int(t) >= 100 for t in _TEMP_RE.findall(folded))
    water = bool(_WATER_RE.search(folded)) \
        and not _NOT_WATER_RE.search(folded) and not hot
    if not water:
        return EvidenceMatch(
            status="unklar",
            reasons="DGRL-Nachweis gefordert — Einstufung nach Fluid, PS "
                    "und DN prüfen (Medium nicht eindeutig Wasser); CE-"
                    "Konformitätserklärung bzw. Herstellererklärung beim "
                    "Hersteller anfordern")
    # ranges and dual ratings count with BOTH ends: 'DN 50-300' or
    # 'PN 10/16' read by their first number alone looked like a small,
    # low-pressure valve
    dns = [int(v) for pair in _DN_RE.findall(folded) for v in pair if v]
    pns = [int(v) for pair in _PN_RE.findall(folded) for v in pair if v]
    if dns and max(dns) <= 200:
        why = f"Wasser mit DN ≤ 200 (genannt: DN {max(dns)})"
    elif pns and max(pns) <= 10:
        why = f"Wasser mit PN ≤ 10 (genannt: PN {max(pns)})"
    else:
        return EvidenceMatch(
            status="unklar",
            reasons="DGRL-Nachweis für Wasser gefordert — DN/PN nicht als "
                    "≤ DN 200 bzw. ≤ PN 10 belegt: Einstufung prüfen "
                    "(Art. 4 Abs. 1 lit. c ii RL 2014/68/EU; "
                    "Wasserversorgungsnetze sind nach Art. 1 Abs. 2 lit. b "
                    "ohnehin ausgenommen)")
    sep = next((e for e in evidence if e.kind == "hersteller-zertifikat"
                and (e.attributes or {}).get("cert") in DGRL_SEP_CERTS),
               None)
    on_file = (f" — Herstellererklärung liegt vor: {sep.title}"
               if sep is not None else
               " — Herstellererklärung (gute Ingenieurpraxis) beim "
               "Hersteller anfordern")
    return EvidenceMatch(
        status="beschaffbar", evidence_id=sep.id if sep else None,
        reasons=f"wahrscheinliche Überforderung: CE nach DGRL gefordert, "
                f"aber {why} liegt unter den Grenzen von Art. 4 Abs. 1 "
                f"lit. c ii RL 2014/68/EU — solche Armaturen werden nach "
                f"guter Ingenieurpraxis hergestellt und dürfen keine CE-"
                f"Kennzeichnung nach DGRL tragen (Art. 4 Abs. 3){on_file}; "
                f"per Bieterfrage klären (TS über ~110 °C oder großes "
                f"Gehäusevolumen ändern die Einstufung)")


_STATUS_RANK = {"fehlt": 0, "unklar": 1, "beschaffbar": 2, "gedeckt": 3}


def _match_manufacturer_cert(cert_name: str, candidates: list,
                             profile: dict,
                             stichtag: Stichtag) -> EvidenceMatch:
    """Product certs are manufacturer PASS-THROUGH: a valid row on file
    covers, a row expiring before the Stichtag or a profile pass-through
    is beschaffbar, an expired row is fehlt."""
    expired: EvidenceItem | None = None
    renewal: tuple | None = None
    for item in candidates:
        if (item.attributes or {}).get("cert") == cert_name:
            validity = _check_validity(item, stichtag, None)
            if validity.state == "ok":
                return EvidenceMatch(
                    status="gedeckt", evidence_id=item.id,
                    reasons=f"{cert_name}-Nachweis des Herstellers "
                            f"{item.issuer or '?'} liegt vor")
            if validity.state == "until-deadline":
                renewal = renewal or (item, validity)
            elif expired is None:
                expired = item
    if renewal is not None:
        item, validity = renewal
        return EvidenceMatch(
            status="beschaffbar", evidence_id=item.id,
            reasons=f"{cert_name}-Nachweis des Herstellers "
                    f"{item.issuer or '?'} {validity.reason} — "
                    f"aktuelles Zertifikat beim Hersteller anfordern")
    for manufacturer, certs in sorted(
            (profile.get("manufacturer_certs") or {}).items()):
        if manufacturer.startswith("_"):
            continue
        if cert_name in (certs or []):
            return EvidenceMatch(
                status="beschaffbar",
                reasons=f"{cert_name} laut Profil über Hersteller "
                        f"{manufacturer} durchreichbar — Zertifikat "
                        f"anfordern")
    if expired is not None:
        validity = _check_validity(expired, stichtag, None)
        return EvidenceMatch(
            status="fehlt", evidence_id=expired.id,
            reasons=f"{cert_name}-Nachweis vorhanden, aber "
                    f"{validity.reason} — erneuern")
    return EvidenceMatch(
        status="fehlt",
        reasons=f"{cert_name}-Nachweis weder hinterlegt noch im "
                f"Herstellerprofil")


def match_criterion(criterion, evidence: list[EvidenceItem],
                    profile: dict, now: datetime, *,
                    deadline: datetime | None = None,
                    deadline_kind: str | None = None,
                    context_text: str = "",
                    stichtag: Stichtag | None = None) -> EvidenceMatch:
    """One criterion against the library. `deadline`/`deadline_kind`
    set the Stichtag (E1) — or `stichtag` directly (a procedure's, see
    procedure_stichtag); `context_text` (the procedure title) only
    feeds the DGRL medium check."""
    if stichtag is None:
        stichtag = stichtag_for(now, deadline, deadline_kind)
    match = _match(criterion, evidence, profile, stichtag, context_text)
    if match.status == "gedeckt":
        kinds = demanded_kinds(criterion)
        if len(kinds) > 1:
            # one structured BT-750 text often carries a whole Nachweis
            # list (register extract + declarations + insurance): the
            # first token decided the kind, and a single insurance row
            # read as 'gedeckt' for the register demand beside it —
            # found on a real enercity notice by the demo run. One row
            # proves one kind; a compound demand is a human's call (or
            # the LLM split's), never gedeckt.
            return EvidenceMatch(
                status="unklar", evidence_id=match.evidence_id,
                reasons=(f"Kriterium verlangt mehrere Nachweisarten "
                         f"({', '.join(sorted(kinds))}) — ein Eintrag "
                         f"deckt nicht alle; aufteilen (tender_assess "
                         f"--llm) oder menschlich prüfen · Teilbefund: "
                         f"{match.reasons}"))
        # every gedeckt names the instant it was checked for — with an
        # unknown deadline that is the honest caveat, not a silent pass
        match.reasons += (f" · geprüft zur {stichtag.label} "
                          f"{_day(stichtag.at)}"
                          if stichtag.at is not None
                          else f" · {stichtag.note}")
    return match


def _match_turnover(text: str, profile: dict) -> EvidenceMatch:
    revenue = profile.get("annual_revenue_eur")
    demanded = parse_amounts_eur(text)
    if revenue is None:
        return EvidenceMatch(
            status="unklar",
            reasons="Umsatzanforderung — Jahresumsatz im Profil "
                    "nicht erfasst")
    if demanded and int(revenue) < demanded[0]:
        return EvidenceMatch(
            status="fehlt",
            reasons=f"Mindestumsatz {demanded[0]:,} EUR über "
                    f"Profilumsatz {int(revenue):,} EUR".replace(
                        ",", ".") + " — Ausweg: Eignungsleihe "
                                    "(§ 47 VgV)")
    note = (f"gefordert {demanded[0]:,} EUR ≤ ".replace(",", ".")
            if demanded else "keine Mindestsumme beziffert; ")
    return EvidenceMatch(
        status="beschaffbar",
        reasons=f"Umsatzerklärung erstellbar — {note}"
                f"Profilumsatz {int(revenue):,} EUR".replace(",", "."))


def _match_dgrl_demand(kind: str | None, cert_name: str | None, text: str,
                       context_text: str, evidence: list[EvidenceItem],
                       profile: dict, stichtag: Stichtag) -> EvidenceMatch:
    dgrl = _match_dgrl(text, context_text, evidence)
    if kind != "hersteller-zertifikat":
        return dgrl
    # 'DVGW-Zulassung und CE nach DGRL' is TWO demands: the weaker result
    # stands and both reasons are preserved.
    cert = _match_manufacturer_cert(
        cert_name, [e for e in evidence if e.kind == kind], profile, stichtag)
    weaker = min((dgrl, cert), key=lambda m: _STATUS_RANK[m.status])
    return EvidenceMatch(status=weaker.status,
                         evidence_id=weaker.evidence_id,
                         reasons=f"{cert.reasons} · {dgrl.reasons}")


def _match_insurance_item(item: EvidenceItem, validity, pending: bool,
                          demanded_amounts: list[int],
                          amounts_unparsed: bool,
                          designators: tuple[str, ...]
                          ) -> tuple[str, EvidenceMatch] | None:
    """Evaluate one insurance candidate when coverage amounts are hinted or
    demanded. Returns ('gedeckt'|'renewal'|'unklar'|'mismatch', match) or
    None to fall through to the generic subject check."""
    if amounts_unparsed:
        return ("unklar", EvidenceMatch(
            status="unklar", evidence_id=item.id,
            reasons=f"{item.title} vorhanden, aber die geforderte "
                    f"Deckungssumme ist nicht maschinell lesbar — "
                    f"manuell prüfen"))
    if not demanded_amounts:
        return None
    raw_cov = (item.attributes or {}).get("deckung_eur")
    try:
        coverage = int(raw_cov) if raw_cov is not None else None
    except (TypeError, ValueError):
        coverage = None
    if coverage is None:
        return ("unklar", EvidenceMatch(
            status="unklar", evidence_id=item.id,
            reasons=f"{item.title} vorhanden, Deckungssumme im Eintrag "
                    f"nicht (numerisch) erfasst — gefordert "
                    f"{demanded_amounts[0]:,} EUR".replace(",", ".")))
    if coverage < demanded_amounts[0]:
        return ("mismatch", EvidenceMatch(
            status="fehlt", evidence_id=item.id,
            reasons=f"Deckung {coverage:,} EUR unter geforderten "
                    f"{demanded_amounts[0]:,} EUR".replace(",", ".")
                    + " — Ausweg: Aufstockungszusage des Versicherers"))
    if not _subject_covers(item, designators):
        named = ("/".join(designators[:2]) if designators
                 else "die geforderte Versicherungsart")
        return ("unklar", EvidenceMatch(
            status="unklar", evidence_id=item.id,
            reasons=f"{item.title}: Deckungssumme reicht, aber {named} "
                    f"ist im Eintrag nicht belegt — manuell prüfen"))
    covered = (f"{item.title}: Deckung {coverage:,} EUR ≥ gefordert "
               f"{demanded_amounts[0]:,} EUR".replace(",", "."))
    if pending:
        return ("renewal", EvidenceMatch(
            status="beschaffbar", evidence_id=item.id,
            reasons=f"{covered}, aber {validity.reason}"))
    return ("gedeckt", EvidenceMatch(
        status="gedeckt", evidence_id=item.id,
        reasons=f"{covered} · {validity.reason}"))


def _match_generic_item(item: EvidenceItem, validity, pending: bool,
                        designators: tuple[str, ...]
                        ) -> tuple[str, EvidenceMatch]:
    """Generic zertifikat/registrierung (and amountless versicherung):
    kind alone never suffices — the demanded designator must appear."""
    if designators and _subject_covers(item, designators):
        if pending:
            return ("renewal", EvidenceMatch(
                status="beschaffbar", evidence_id=item.id,
                reasons=f"{item.title} deckt {'/'.join(designators[:2])}, "
                        f"aber {validity.reason}"))
        return ("gedeckt", EvidenceMatch(
            status="gedeckt", evidence_id=item.id,
            reasons=f"{item.title} ({validity.reason}) — deckt "
                    f"{'/'.join(designators[:2])}"))
    named = "/".join(designators[:2]) if designators else "konkrete Anforderung"
    return ("unklar", EvidenceMatch(
        status="unklar", evidence_id=item.id,
        reasons=f"{item.title} ist der Art nach passend, aber {named} "
                f"ist im Eintrag nicht belegt — manuell prüfen"))


def _match_candidates(kind: str, candidates: list[EvidenceItem], text: str,
                      designators: tuple[str, ...], stichtag: Stichtag,
                      freshness, freshness_unparsed: bool,
                      demanded_amounts: list[int],
                      amounts_unparsed: bool) -> EvidenceMatch:
    buckets: dict[str, EvidenceMatch | None] = {
        "renewal": None, "unklar": None, "mismatch": None, "invalid": None,
    }
    needed_refs = parse_reference_count(text) if kind == "referenz" else 1
    matched_refs: list[tuple[EvidenceItem, str]] = []

    def _record(slot: str, match: EvidenceMatch) -> None:
        if buckets[slot] is None:
            buckets[slot] = match

    for item in candidates:
        validity = _check_validity(item, stichtag, freshness)
        if validity.state == "invalid":
            _record("invalid", EvidenceMatch(
                status="fehlt", evidence_id=item.id,
                reasons=f"{item.title}: {validity.reason}"))
            continue
        pending = validity.state == "until-deadline"
        if freshness_unparsed:
            _record("unklar", EvidenceMatch(
                status="unklar", evidence_id=item.id,
                reasons=f"{item.title} vorhanden, aber die "
                        f"Frischeanforderung ist nicht maschinell "
                        f"lesbar — Datum manuell prüfen"))
            continue
        if kind == "referenz":
            ref_status, ref_reasons = _match_reference(text, item)
            if ref_status == "gedeckt" and pending:
                _record("unklar", EvidenceMatch(
                    status="unklar", evidence_id=item.id,
                    reasons=f"Referenz „{item.title}“: {ref_reasons} "
                            f"— aber {validity.reason}; Stichtag des "
                            f"Referenzzeitraums prüfen"))
            elif ref_status == "gedeckt":
                matched_refs.append((item, ref_reasons))
                if len(matched_refs) >= needed_refs:
                    first, first_reasons = matched_refs[0]
                    note = (f" · {len(matched_refs)} von {needed_refs} "
                            f"geforderten Referenzen"
                            if needed_refs > 1 else "")
                    return EvidenceMatch(
                        status="gedeckt", evidence_id=first.id,
                        reasons=f"Referenz „{first.title}“: "
                                f"{first_reasons}{note}")
            elif ref_status == "unklar":
                _record("unklar", EvidenceMatch(
                    status="unklar", evidence_id=item.id,
                    reasons=f"Referenz „{item.title}“: {ref_reasons}"))
            elif ref_status == "fehlt-attr":
                _record("mismatch", EvidenceMatch(
                    status="fehlt", evidence_id=item.id,
                    reasons=f"Referenz „{item.title}“: {ref_reasons} — "
                            f"nächste vorhandene Referenz, deckt die "
                            f"Anforderung nicht"))
            continue

        outcome = (
            _match_insurance_item(
                item, validity, pending, demanded_amounts,
                amounts_unparsed, designators)
            if kind == "versicherung" else None
        )
        if outcome is None:
            outcome = _match_generic_item(item, validity, pending, designators)
        slot, match = outcome
        if slot == "gedeckt":
            return match
        _record(slot, match)

    if matched_refs:
        first, first_reasons = matched_refs[0]
        return EvidenceMatch(
            status="fehlt", evidence_id=first.id,
            reasons=f"nur {len(matched_refs)} von {needed_refs} "
                    f"geforderten Referenzen belegt (z. B. "
                    f"„{first.title}“: {first_reasons}) — weitere "
                    f"Referenz nachweisen")
    for slot in ("renewal", "unklar", "mismatch", "invalid"):
        if buckets[slot] is not None:
            return buckets[slot]
    return EvidenceMatch(
        status="fehlt",
        reasons=f"kein Eintrag der Art '{kind}' in der Nachweisbibliothek")


def _match(criterion, evidence: list[EvidenceItem], profile: dict,
           stichtag: Stichtag, context_text: str) -> EvidenceMatch:
    text = f"{criterion.verbatim_quote or ''} {criterion.description or ''}"

    if criterion.code == "performance":
        return EvidenceMatch(
            status="unklar",
            reasons="Ausführungsbedingung (BT-70) — kein "
                    "Eignungsnachweis; inhaltlich zur Kenntnis nehmen")
    if criterion.code == "company-legal-form":
        return EvidenceMatch(
            status="unklar",
            reasons="Rechtsform-/ARGE-Auflage — organisatorische "
                    "Entscheidung, kein Bibliotheksnachweis")
    if (getattr(criterion, "source_tier", None) == "notice-prose"
            and criterion.family == "sonstig"
            and getattr(criterion, "extraction", None) == "deterministic"):
        return EvidenceMatch(
            status="unklar",
            reasons="Prosa-Block ungetrennt — erst den LLM-Lauf "
                    "ausführen (tender_assess --llm)")
    if criterion.code in TURNOVER_CODES:
        return _match_turnover(text, profile)

    kind, cert_name, designators = _kind_for(criterion)
    if criterion.binds == "product" and demands_dgrl(text):
        return _match_dgrl_demand(
            kind, cert_name, text, context_text, evidence, profile, stichtag)
    if kind is None:
        return EvidenceMatch(
            status="unklar",
            reasons="Nachweisart nicht maschinell zuordenbar — "
                    "menschliche Prüfung")

    candidates = [e for e in evidence if e.kind == kind]
    if kind == "hersteller-zertifikat":
        return _match_manufacturer_cert(cert_name, candidates, profile,
                                        stichtag)
    if kind == "eigenerklaerung":
        return _match_eigenerklaerung(criterion, designators, candidates,
                                      profile)

    freshness = parse_freshness(text)
    freshness_unparsed = has_freshness_hint(text) and freshness is None
    demanded_amounts = (parse_amounts_eur(text)
                        if kind == "versicherung" else [])
    amounts_unparsed = (kind == "versicherung"
                        and has_amount_hint(text)
                        and not demanded_amounts)
    return _match_candidates(
        kind, candidates, text, designators, stichtag,
        freshness, freshness_unparsed, demanded_amounts, amounts_unparsed)


def coverage_from_rows(session, procedure) -> MatchSummary | None:
    """The LATEST match run reconstructed as a MatchSummary — verdict
    recomputations must not silently drop evidence coverage (review
    find: criteria re-runs erased the flags). None = no run yet, OR a
    run that no longer covers today's criteria."""
    latest = session.execute(select(CriterionEvidence.match_run).where(
        CriterionEvidence.procedure_id == procedure.id,
    ).order_by(CriterionEvidence.created_at.desc(),
               CriterionEvidence.match_run).limit(1)).scalar()
    if latest is None:
        return None
    rows = session.execute(select(CriterionEvidence).where(
        CriterionEvidence.match_run == latest,
    ).order_by(CriterionEvidence.created_at)).scalars().all()
    # STALENESS: the go/no-go engine treats "coverage present" as proof
    # that the library was consulted and SKIPS its own cert/Referenz/PQ
    # scans. When newer criteria arrived since this run (a document
    # ingested, an LLM prose split), those demands were in neither
    # place — assessed by nobody, absent from the verdict, and a
    # procedure could read 'go' with an unexamined ISO demand in it.
    # Stale coverage counts as NO coverage: the scans run again.
    assessed = {row.criterion_id for row in rows}
    current = {c.id for c in authoritative_criteria(session, procedure)
               if c.code != "none-found"}
    if current - assessed:
        return None
    summary = MatchSummary()
    for row in rows:
        setattr(summary, row.status, getattr(summary, row.status) + 1)
        summary.rows.append({"criterion_id": str(row.criterion_id),
                             "family": None, "status": row.status,
                             "reasons": row.reasons, "quote": ""})
    summary.demo = _demo_backed(session, [r.evidence_id for r in rows])
    return summary


def _demo_backed(session, evidence_ids) -> int:
    """How many of these rows rest on DEMO evidence (attributes demo)."""
    from app.tenders.evidence_status import is_demo_evidence
    ids = [i for i in evidence_ids if i is not None]
    if not ids:
        return 0
    demo = {item.id for item in session.execute(select(EvidenceItem).where(
        EvidenceItem.id.in_(set(ids)))).scalars() if is_demo_evidence(item)}
    return sum(1 for i in ids if i in demo)


def _match_all(session, procedure, profile: dict,
               now: datetime) -> list[tuple]:
    """(criterion, EvidenceMatch) for every authoritative criterion —
    pure, nothing written. Deterministic order.

    DEMO evidence (scripts.demo tender) and the demo company profile
    count only for a demo-scoped procedure: in the one shared library
    they made real procedures read 'gedeckt' on a fictional ISO
    certificate and a fictional insurance."""
    from app.tenders.evidence_status import is_demo_evidence
    from app.tenders.profile import is_demo_procedure, profile_for
    demo_scope = is_demo_procedure(session, procedure)
    profile = profile_for(session, procedure, profile)
    evidence = [item for item in current_evidence(session)
                if demo_scope or not is_demo_evidence(item)]
    criteria = [c for c in authoritative_criteria(session, procedure)
                if c.code != "none-found"]
    stichtag = procedure_stichtag(procedure, now)
    return [(criterion, match_criterion(
                criterion, evidence, profile, now,
                context_text=procedure.title or "", stichtag=stichtag))
            for criterion in sorted(criteria,
                                    key=lambda c: (c.created_at, c.id))]


def _persist(session, procedure, matches: list[tuple]) -> MatchSummary:
    run = uuid.uuid4()
    summary = MatchSummary()
    for criterion, match in matches:
        session.add(CriterionEvidence(
            procedure_id=procedure.id, criterion_id=criterion.id,
            evidence_id=match.evidence_id, match_run=run,
            status=match.status, reasons=match.reasons))
        setattr(summary, match.status,
                getattr(summary, match.status) + 1)
        summary.rows.append({
            "criterion_id": str(criterion.id), "family": criterion.family,
            "status": match.status, "reasons": match.reasons,
            "quote": (criterion.verbatim_quote or
                      criterion.description or "")[:160]})
    session.flush()
    summary.demo = _demo_backed(session, [m.evidence_id
                                          for _, m in matches])
    return summary


def match_procedure(session, procedure, profile: dict,
                    now: datetime | None = None) -> MatchSummary:
    """One match run over the procedure's authoritative criteria —
    INSERT-only rows, one status per criterion, deterministic. The
    Stichtag is the procedure's latest door (procedure_stichtag; the
    stage's: Teilnahmeantrag for a two-stage procedure, else Angebot)."""
    now = now or datetime.now(timezone.utc)
    return _persist(session, procedure,
                    _match_all(session, procedure, profile, now))


def _latest_run_rows(session, procedure) -> list:
    latest = session.execute(select(CriterionEvidence.match_run).where(
        CriterionEvidence.procedure_id == procedure.id,
    ).order_by(CriterionEvidence.created_at.desc(),
               CriterionEvidence.match_run).limit(1)).scalar()
    if latest is None:
        return []
    return session.execute(select(CriterionEvidence).where(
        CriterionEvidence.match_run == latest)).scalars().all()


@dataclass
class CoverageRefresh:
    coverage: MatchSummary | None
    rerun: str | None = None        # None = nothing written | frist |
    #                                 abweichung
    changed: bool = False           # the (status, evidence) set moved —
    #                                 what a signed-off package rests on


def refresh_coverage(session, procedure, profile: dict,
                     now: datetime | None = None,
                     stichtag_moved: bool = False) -> CoverageRefresh:
    """Keep a procedure's evidence coverage current.

    Only for procedures the library was consulted for at least once (a
    stored run): the first match stays the operator's --evidence step.
    A stored run is checked against a fresh deterministic match (nothing
    written unless something changed):
      - `stichtag_moved` (the caller changed the deadlines): always a new
        run — its gedeckt rows name the instant they were checked for,
        and the old instant is no longer the one that counts
        (Fristerstreckung past a certificate's expiry read gedeckt);
      - otherwise a new run only when a criterion's status or evidence
        differs (a certificate expired since an unknown-deadline check,
        a library change, new criteria) — a daily run over an unchanged
        procedure writes nothing.
    Without a stored run: coverage_from_rows(...) — unchanged behaviour."""
    stored = _latest_run_rows(session, procedure)
    if not stored:
        return CoverageRefresh(coverage_from_rows(session, procedure))
    now = now or datetime.now(timezone.utc)
    fresh = _match_all(session, procedure, profile, now)
    before = sorted((str(r.criterion_id), r.status, str(r.evidence_id))
                    for r in stored)
    after = sorted((str(c.id), m.status, str(m.evidence_id))
                   for c, m in fresh)
    if not stichtag_moved and before == after:
        return CoverageRefresh(coverage_from_rows(session, procedure))
    # criterion ids change with every harvest generation; what a package
    # sign-off rests on is the set of statuses and the files behind them
    changed = (sorted(entry[1:] for entry in before)
               != sorted(entry[1:] for entry in after))
    return CoverageRefresh(_persist(session, procedure, fresh),
                           "frist" if stichtag_moved else "abweichung",
                           changed)

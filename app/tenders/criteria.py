"""Deterministic criteria tier (T4a/T4c, ratified 2026-08-06).

Parses participation criteria from archived eForms notice XML — the
structured layer that carries them machine-readably in 88% of German
notices (measured live; Austrian notices point at the Vergabeunterlagen
in 97%, which is the T3 document layer's job and the LLM task's input).

Generation facts (verified against the raw eForms-SDK files, tags
1.11.2..1.15.1 — see codelists.py): the criterion rework happened in
SDK 1.12.0. Pre-1.12: BT-747 coarse selection codes + BT-748 usage
marker + BT-749 name; 1.12+: 32 granular slc-* codes (BT-809), granular
exg-* exclusion codes, BT-806/BT-821 source pointers. BT-750
(description) and BT-67(b) (exclusion free text) survive across ALL
versions. The parse is listName-DRIVEN — the @listName discriminators
('exclusion-ground', 'selection-criterion', '...-source', 'usage') are
stable across every generation, so no version branch is needed; the
customizationID is captured for observability only (TED: eforms-sdk-X.Y;
eForms-DE notices carry eforms-de-X.Y instead).

Everything here is deterministic: codes map through the vendored
tables, free text is carried as verbatim_quote for the reviewer and the
LLM tier, families the code cannot decide honestly become 'sonstig' —
flag-never-guess applies to classification too.
"""

import re
import xml.etree.ElementTree as ET

from app.tenders import safexml
from app.tenders.codelists import (
    EXCLUSION_GROUND_LABELS,
    SELECTION_CRITERION_FAMILIES,
    SELECTION_CRITERION_LABELS,
    USAGE_NOT_USED,
)
from app.tenders.safexml import local_name as _local
from app.tenders.safexml import subtree_text as _text_of

_TEMPLATE_PLACEHOLDER_RE = re.compile(r"^\{\d+\}$")


def _description_of(block) -> str | None:
    """BT-750 / BT-67(b) free text: multilingual via @languageID —
    German preferred, first language as deterministic fallback. An
    unfilled tool placeholder is NO text: two real Austrian notices carry
    '{0}' as the Description of all 25 exclusion grounds, which the
    Nachweis-Check then showed 25 times instead of the German labels."""
    descriptions = [c for c in block if _local(c.tag) == "Description"
                    and _text_of(c)
                    and not _TEMPLATE_PLACEHOLDER_RE.match(_text_of(c))]
    if not descriptions:
        return None
    german = next((d for d in descriptions
                   if (d.get("languageID") or "").upper() == "DEU"), None)
    return _text_of(german if german is not None else descriptions[0])


def sdk_version(root) -> str | None:
    for node in root.iter():
        if _local(node.tag) == "CustomizationID" and node.text:
            return node.text.strip()
    return None


def parse_eforms_criteria(payload: bytes) -> dict | None:
    """Archived eForms XML -> {criteria: [...], criteria_in_documents,
    sdk}. None = not parseable as XML. Criterion dicts carry the
    tender_criterion column vocabulary (family, code, binds,
    verbatim_quote, description, source_tier='structured')."""
    try:
        root = safexml.fromstring(payload)
    except ET.ParseError:
        return None
    sdk = sdk_version(root)
    criteria: list[dict] = []
    in_documents = False
    seen: set[tuple] = set()

    def _add(family, code, quote, description):
        key = (family, code, (quote or "")[:200])
        if key in seen:
            return              # lot-repeated blocks collapse (BT-15 style)
        seen.add(key)
        criteria.append({
            "family": family, "code": code,
            "binds": "bidder",  # product criteria never travel in these
            "verbatim_quote": quote or None,     # fields — they live in
            "description": description,          # the LV (T3) and specs
            "source_tier": "structured",
            "curable": None, "extraction": "deterministic",
        })

    def _codes_in(block, listname):
        return [(node.text or "").strip() for node in block.iter()
                if _local(node.tag) in ("TendererRequirementTypeCode",
                                        "CriterionTypeCode")
                and node.get("listName") == listname
                and (node.text or "").strip()]

    for node in root.iter():
        name = _local(node.tag)
        if name == "SpecificTendererRequirement":
            # BT-67: one block per exclusion ground, code + sibling
            # Description (the German prose); source pointers share the
            # block shape and are recognized by their listName
            for pointer in _codes_in(node, "exclusion-grounds-source") \
                    + _codes_in(node, "selection-criteria-source"):
                # anything but epo-notice means the criteria live OUTSIDE
                # this XML — in the Vergabeunterlagen OR the ESPD request
                # (epo-sub-espd in SDK 1.12-1.13, epo-acc-espd-request
                # 1.14+; see codelists.CRITERIA_SOURCE_CODES). Matching
                # only epo-procurement-document let a real archived
                # SDK-1.14 notice whose both pointers are ESPD read 'go'
                # with every exclusion and selection criterion unread.
                # An unknown future code is unread, not absent.
                if pointer != "epo-notice":
                    in_documents = True
            for code in _codes_in(node, "exclusion-ground"):
                _add("ausschluss", code, _description_of(node),
                     EXCLUSION_GROUND_LABELS.get(code, code))
        elif name == "SelectionCriteria":
            # BT-747 (CriterionTypeCode) / BT-809
            # (TendererRequirementTypeCode) — same listName either way.
            # Pre-1.12 carries BT-748: a criterion marked n-used is
            # LISTED but does not apply — skip it, storing it would
            # invent a requirement
            usage = [(u.text or "").strip() for u in node.iter()
                     if u.get("listName") == "usage"
                     and (u.text or "").strip()]
            if USAGE_NOT_USED in usage:
                continue
            quote = _description_of(node)
            thresholds = [(p.text or "").strip() for p in node.iter()
                          if _local(p.tag) == "ParameterNumeric"
                          and (p.text or "").strip()]
            if thresholds:
                extra = f"Parameter: {', '.join(thresholds)}"
                quote = f"{quote} · {extra}" if quote else extra
            codes = _codes_in(node, "selection-criterion")
            if not codes and quote:
                _add("sonstig", None, quote, None)
            for code in codes:
                _add(SELECTION_CRITERION_FAMILIES.get(code, "sonstig"),
                     code, quote,
                     SELECTION_CRITERION_LABELS.get(code, code))
        elif name == "TendererQualificationRequest":
            # legal-form / ARGE demands travel as prose in every
            # generation
            legal_form = next(
                (c for c in node if _local(c.tag) == "CompanyLegalForm"),
                None)
            if legal_form is not None and _text_of(legal_form):
                _add("formal", "company-legal-form",
                     _text_of(legal_form), "Rechtsform / ARGE-Auflage")
        elif name == "ContractExecutionRequirement":
            # BT-744: a machine-readable "submission must carry an
            # electronic signature" flag with NO Description. The prose
            # rule below dropped it, so the go/no-go QES check — a real
            # bid prerequisite — never saw a demand the notice states
            # outright (3 of 17 real Austrian competitions).
            for flag in node:
                if _local(flag.tag) == "ExecutionRequirementCode" \
                        and flag.get("listName") == "esignature-submission" \
                        and (flag.text or "").strip().lower() == "true":
                    _add("formal", "esignature-submission", None,
                         "Qualifizierte elektronische Signatur für die "
                         "Angebotsabgabe erforderlich")
            # BT-70: execution conditions — formal-prozedural, prose
            code = next((c.text for c in node
                         if _local(c.tag) == "ExecutionRequirementCode"
                         and c.get("listName") != "esignature-submission"
                         and c.text), None)
            description = next(
                (c for c in node if _local(c.tag) == "Description"), None)
            if description is not None and _text_of(description):
                _add("formal", (code or "").strip() or None,
                     _text_of(description), "Ausführungsbedingung")

    return {"criteria": criteria, "criteria_in_documents": in_documents,
            "sdk": sdk}

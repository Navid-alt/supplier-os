"""Leistungsverzeichnis ingestion (M12 step T3): tender documents ->
structured positions -> harvested specs -> catalog match.

Parsers are deterministic and format-specific:
  gaeb-xml   GAEB DA XML (X81/X83 incl. Z variants), namespace-agnostic
             by local names (versions 3.1/3.2/3.3 differ only in ns).
             Item structure verified against the official 83Z sample:
             Item[@RNoPart] > QU, Qty?, Description > CompleteText >
             OutlineText (short) / DetailTxt (long), texts in nested
             span elements; category numbers from ancestor BoQCtgy
             RNoParts.
  gaeb90     legacy fixed-line records (.d81/.d83) — parser added against
             real probe samples.
  onlv       ÖNORM A 2063 — Austria; included only if a real sample
             verified it, else documented-deferred.

Spec harvesting is the catalog-enrichment approach pointed at LV text:
the SHARED normalization dictionaries (DN/PN incl. dual ratings,
Werkstoff clause scan, Anschluss consume-scan, family terms) — no LLM in
T3 (ratified; an eval-gated extraction upgrade is its own measured
decision if real-LV miss rates demand it). Every position carries a
creation-time German reasons string for what was harvested and why.

Matching calls the SAME match_position() the quote pipeline uses,
against the pinned active catalog batch; candidates are stored with
their reasoning plus the batch id (pinning transparency).
"""

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from app.matching import match_position
from app.models import (
    CatalogImportBatch,
    CatalogProduct,
    TenderDocument,
    TenderPosition,
)
from app.normalization import (
    FAMILY_TERMS,
    anschluss_hits,
    fold_text,
    normalize_dn,
    normalize_pn,
    normalize_werkstoff,
    scan_anschluss,
    scan_family,
)
from app.tenders import safexml
from app.tenders.safexml import local_name as _local
from app.tenders.safexml import subtree_text as _subtree_text

# LV prose says "Schieber" where catalogs say "Absperrschieber" — an
# LV-only extension, deliberately NOT in the shared FAMILY_TERMS so
# catalog imports keep their measured semantics. Accessory compounds
# must not fire it: a Schieberschlüssel is a KEY, not a valve (real
# ASFINAG position caught this).
LV_EXTRA_FAMILY_TERMS = (("schieber", "absperrschieber"),)
LV_FAMILY_BLOCKERS = ("schieberschluessel", "schieberschlüssel")
# accessory heads: when one of these appears BEFORE the family term the
# position is FOR a valve, not a valve ("Einbaugarnitur für
# Absperrschieber") — family stays empty, honestly
LV_ACCESSORY_TERMS = ("einbaugarnitur", "schluessel", "kappe", "ersatz",
                      "zubehoer", "dichtung", "antrieb", "verlaengerung",
                      "montageset")

# the range lookahead must fire ONLY on an actual range endpoint (a
# following number), never on the standard 'DN80/PN16' notation or on
# compounds like 'DN100-Rohr' — those were silently dropped, no spec
# AND no flag, the one outcome flag-never-guess forbids
_DN_RE = re.compile(r"\bDN\s?(\d{1,4})\b(?!\s*[-/]\s*(?:DN\s?)?\d)")
# 'DN100-DN65' / 'DN50 - DN32': a RANGE position (reducers, series
# spans) — harvesting the surviving endpoint would be a guess
_DN_RANGE_RE = re.compile(r"\bDN\s?\d{1,4}\s*[-/]\s*(?:DN\s?)?\d{1,4}\b")
_PN_DUAL_RE = re.compile(r"\bPN\s?\d{1,3}\s*/\s*(?:PN\s?)?\d{1,3}\b")
_PN_RE = re.compile(r"\bPN\s?\d{1,3}(?:[.,]\d)?\b")


_XML_ROOT_RE = re.compile(rb"<\s*(?![?!])([A-Za-z0-9_.:-]+)")


def detect_format(payload: bytes, filename: str = "") -> str | None:
    name = (filename or "").lower()
    head = payload[:400].lstrip()
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:].lstrip()        # real ABK8 files carry a BOM
    if head.startswith((b"<?xml", b"<")):
        # the ROOT element decides, not a substring: an .onlv whose
        # first 2000 bytes mention "GAEB" misdetected as gaeb-xml, and
        # the whole ÖNORM A2063 FAMILY sniffed as onlv — a real
        # Leistungsbuch (.onlb, root 'onlb') then ingested as ~19,000
        # junk 'positions'
        match = _XML_ROOT_RE.search(payload[:2000])
        root = (match.group(1).split(b":")[-1].lower()
                if match else b"")
        if root == b"gaeb":
            return "gaeb-xml"
        if root == b"onlv":
            return "onlv"
        return None
    # real GAEB 90 files open with a numeric record OR a T0/T1
    # contractual text block preceding record 00
    if re.match(rb"^(\d{2}|T\d)", head):
        if any(name.endswith(s) for s in (".d81", ".d82", ".d83", ".d84")):
            return "gaeb90"
        if b"\r\n" in payload[:200] or b"\n" in payload[:200]:
            return "gaeb90"
    return None


# ------------------------------------------------------------ GAEB XML

def parse_gaeb_xml(payload: bytes) -> list[dict]:
    """All Items of the BoQ with their full position numbers, quantities
    and texts. Tolerant of the Z variants (no Qty) and of style spans."""
    root = safexml.fromstring(payload)
    positions: list[dict] = []

    def walk(node, rn_parts: tuple):
        tag = _local(node.tag)
        if tag == "BoQCtgy":
            rn_parts = rn_parts + ((node.get("RNoPart") or "").strip(),)
        if tag == "Item":
            item_rn = (node.get("RNoPart") or "").strip()
            # RNoIndex distinguishes Grund-/Alternativpositionen sharing
            # one RNoPart — without it they collapse to identical rn
            index = (node.get("RNoIndex") or "").strip()
            rn = ".".join(p for p in rn_parts + (item_rn,) if p) \
                + (f".{index}" if index else "")
            unit = quantity = None
            quantity_open = False
            short = long_ = None
            for child in node:
                child_tag = _local(child.tag)
                if child_tag == "QU":
                    unit = (child.text or "").strip() or None
                elif child_tag == "Qty":
                    try:
                        quantity = Decimal((child.text or "").strip())
                    except (InvalidOperation, AttributeError):
                        quantity = None
                elif child_tag == "QtyTBD":
                    # 'Menge offen' exists in BOTH formats; only the
                    # GAEB90 path carried the flag — the XML path
                    # silently dropped the ausschreiberseitig marker
                    quantity_open = (child.text or "").strip().lower() \
                        in ("yes", "true", "1")
                elif child_tag == "Description":
                    for part in child.iter():
                        part_tag = _local(part.tag)
                        if part_tag == "OutlineText":
                            # real converter output places OutlTSA/OutlTSB
                            # flag elements ('No'/'Yes') as SIBLINGS of the
                            # text — extract from TextOutlTxt only, else
                            # the flag text leaks into the short text
                            texts = [t for t in part.iter()
                                     if _local(t.tag) == "TextOutlTxt"]
                            short = " ".join(
                                _subtree_text(t) for t in texts) or None \
                                if texts else _subtree_text(part) or None
                        elif part_tag == "DetailTxt":
                            long_ = _subtree_text(part) or None
            positions.append({"rn": rn, "quantity": quantity,
                              "unit": unit, "quantity_open": quantity_open,
                              "short_text": short, "long_text": long_})
            return
        for child in node:
            walk(child, rn_parts)

    walk(root, ())
    return positions


# ------------------------------------------------------------- harvest

def harvest(short_text: str | None, long_text: str | None) -> dict:
    """Deterministic spec harvest via the shared dictionaries. The short
    text (the position's own words) outranks the long text; values are
    canonical or candidate lists, ambiguity is preserved, nothing is
    guessed. Returns {family, specs, reasons}."""
    short = short_text or ""
    combined = " ".join(t for t in (short_text, long_text) if t)
    specs: dict = {}
    reasons: list[str] = []

    dn_blocked = False
    for source, label in ((short, "Kurztext"), (combined, "Langtext")):
        if "dn" in specs or dn_blocked or not source:
            continue
        ranged = _DN_RANGE_RE.search(source)
        if ranged:
            reasons.append(f"DN-Bereich „{ranged.group(0)}“ ✗ "
                           f"(Bereichsposition, kein Einzelwert)")
            dn_blocked = True
            continue
        hits = {m for m in _DN_RE.findall(source)}
        if len(hits) == 1:
            norm = normalize_dn(f"DN{hits.pop()}")
            if norm.status == "ok":
                specs["dn"] = norm.value
                reasons.append(f"DN {norm.value} ✓ ({label})")
        elif len(hits) > 1:
            reasons.append(f"DN mehrdeutig ({sorted(hits)}) ✗")
            dn_blocked = True

    for source, label in ((short, "Kurztext"), (combined, "Langtext")):
        if "pn" in specs or not source:
            continue
        dual = _PN_DUAL_RE.search(source)
        singles = {m for m in _PN_RE.findall(source)}
        if dual:
            # a dual rating plus a DIFFERENT further PN statement in the
            # same text is a conflict, not a resolution. Compare on
            # normalized spelling: 'PN 16' inside the dual and 'PN16'
            # outside it are the SAME statement, and the raw-string
            # comparison false-flagged them as ambiguous
            def _key(text):
                return re.sub(r"\s+", "", text).upper()
            inside_dual = {_key(m) for m in _PN_RE.findall(dual.group(0))}
            if {_key(s) for s in singles} - inside_dual:
                reasons.append(f"PN mehrdeutig ({sorted(singles)} neben "
                               f"„{dual.group(0)}“) ✗")
                break
            raw = dual.group(0)
        elif len(singles) == 1:
            raw = singles.pop()
        elif len(singles) > 1:
            reasons.append(f"PN mehrdeutig ({sorted(singles)}) ✗")
            break
        else:
            continue
        norm = normalize_pn(raw)
        if norm.status == "ok":
            specs["pn"] = norm.value
            reasons.append(f"PN {norm.value} ✓ ({label})")
        elif norm.status == "ambiguous":
            specs["pn"] = sorted(norm.candidates)
            joined = "/".join(str(c) for c in sorted(norm.candidates))
            reasons.append(f"PN {joined} (Doppelnennung) ✓ ({label})")

    # Werkstoff: a Gehäuse clause anywhere outranks the whole text — in
    # prose like "Gehäuse aus Sphäroguss ..., Scheibe 1.4408" the
    # embedded trim Werkstoffnummer would otherwise become the body
    # material (component-scoping, same rule as the catalog importer)
    def _werkstoff_of(text):
        if not text:
            return None
        # split on clause boundaries WITHOUT cutting inside dotted
        # Werkstoffnummern or decimals: a bare [.;] split turned
        # "Gehäuse 1.0619" into "Gehäuse 1" + "0619", the clause then
        # held no material, and the trim material pooled in from the
        # whole text — a wrong-material auto-match, not a flag. A [.,]
        # stays only with digits on BOTH sides ("1.4408", "2,5");
        # "EN-GJS-400-15, Scheibe" still splits after the digit
        clauses = [c for c in re.split(r";|(?<!\d)[.,]|[.,](?!\d)", text)
                   if "gehäuse" in c.lower() or "gehaeuse" in c.lower()]
        if clauses:
            clause_norm = normalize_werkstoff(" ".join(clauses))
            if clause_norm.status in ("ok", "ambiguous"):
                return clause_norm
        return normalize_werkstoff(text)

    werkstoff = _werkstoff_of(short) or normalize_werkstoff("")
    source_label = "Kurztext"
    if werkstoff.status not in ("ok", "ambiguous") and long_text:
        werkstoff = _werkstoff_of(long_text)
        source_label = "Langtext"
    if werkstoff.status == "ok":
        specs["werkstoff"] = werkstoff.value
        reasons.append(f"Werkstoff {werkstoff.value} ✓ ({source_label})")
    elif werkstoff.status == "ambiguous":
        specs["werkstoff"] = sorted(werkstoff.candidates)
        joined = "/".join(sorted(werkstoff.candidates))
        reasons.append(f"Werkstoff {joined} (Kandidaten) ({source_label})")

    # short text outranks long AND an ambiguous short text is a
    # deliberate block — falling through to the long text would let
    # series prose override the position's own conflicting words
    short_hits = anschluss_hits(short)
    if len(short_hits) == 1:
        specs["anschluss"] = next(iter(short_hits))
        reasons.append(f"Anschluss {specs['anschluss']} ✓ (Kurztext)")
    elif len(short_hits) > 1:
        reasons.append(f"Anschluss mehrdeutig "
                       f"({'/'.join(sorted(short_hits))}) ✗")
    else:
        anschluss = scan_anschluss(long_text)
        if anschluss:
            specs["anschluss"] = anschluss
            reasons.append(f"Anschluss {anschluss} ✓ (Langtext)")

    def _family_of(text):
        """Family term, unless an accessory head precedes it ('Einbau-
        garnitur für Absperrschieber' is FOR a valve, not a valve)."""
        if not text:
            return None
        folded = fold_text(text)
        if "schieberschluessel" in folded:
            return None
        family_term = scan_family(text)
        if family_term:
            family_pos = min((folded.find(fold_text(term))
                              for term, _fam in FAMILY_TERMS
                              if fold_text(term) in folded), default=-1)
            accessory_pos = min((folded.find(term)
                                 for term in LV_ACCESSORY_TERMS
                                 if term in folded), default=-1)
            if accessory_pos != -1 and (family_pos == -1
                                        or accessory_pos < family_pos):
                return None
        return family_term

    family = _family_of(short) or _family_of(long_text)
    if family is None:
        low = fold_text(" ".join(t for t in (short, long_text or "")
                                 if t))
        if (not any(blocker in low for blocker in LV_FAMILY_BLOCKERS)
                and not any(term in fold_text(short) for term in
                            LV_ACCESSORY_TERMS)):
            family = next((fam for term, fam in LV_EXTRA_FAMILY_TERMS
                           if term in low), None)
    if family:
        reasons.append(f"Familie: {family}")
    else:
        reasons.append("Familie unbekannt ✗ (kein Katalog-Match möglich)")

    return {"family": family, "specs": specs,
            "reasons": " · ".join(reasons)}


# ------------------------------------------------------------ matching

def _load_products(session, batch_id) -> list[dict]:
    rows = session.execute(select(CatalogProduct).where(
        CatalogProduct.import_batch_id == batch_id)).scalars().all()
    return [{"id": p.id, "article_no": p.article_no, "name": p.name,
             "description": p.description,
             "product_family": p.product_family,
             "attributes": p.attributes} for p in rows]


def active_batch(session) -> CatalogImportBatch | None:
    return session.execute(select(CatalogImportBatch).where(
        CatalogImportBatch.active).order_by(
        CatalogImportBatch.created_at.desc())).scalars().first()


def ingest_lv(session, document: TenderDocument, payload: bytes,
              batch: CatalogImportBatch | None = None) -> dict:
    """Parse -> harvest -> match -> persist positions for one document.
    Idempotent per document: existing positions short-circuit. Returns
    the coverage stats that make the step measurable."""
    existing = session.query(TenderPosition).filter_by(
        document_id=document.id).count()
    if existing:
        return {"skipped": "document already ingested",
                "positions": existing}

    fmt = document.fmt or detect_format(payload, document.filename or "")
    if fmt == "gaeb-xml":
        parsed = parse_gaeb_xml(payload)
    elif fmt == "gaeb90":
        from app.tenders.gaeb90 import parse_gaeb90
        parsed = parse_gaeb90(payload)
    elif fmt == "onlv":
        from app.tenders.onlv import parse_onlv
        parsed = parse_onlv(payload)
    else:
        return {"error": f"unsupported or unrecognized format: {fmt}"}

    batch = batch or active_batch(session)
    products = _load_products(session, batch.id) if batch else []
    now = datetime.now(timezone.utc)
    stats = {"positions": 0, "with_family": 0, "with_dn": 0, "with_pn": 0,
             "with_werkstoff": 0, "auto": 0, "open": 0, "unmatched": 0}
    for index, position in enumerate(parsed, start=1):
        harvested = harvest(position["short_text"], position["long_text"])
        if position.get("quantity_open"):
            harvested["reasons"] += (" · Menge offen (ausschreiberseitig,"
                                     " GAEB-Kennzeichen)")
        if position.get("pos_kind"):
            # Alternativ-/Bedarfs-/Wahl-/Eventualposition: declared by
            # the file, surfaced verbatim — this is NOT firm demand
            harvested["reasons"] += (f" · {position['pos_kind']} "
                                     f"(kein Festbedarf)")
        if position.get("has_unterbeschreibung"):
            harvested["reasons"] += (" · Unterbeschreibung vorhanden "
                                     "(nicht übernommen)")
        candidates: list = []
        chosen = False
        if products and harvested["family"]:
            result = match_position(
                {"line_no": index,
                 "product_family": harvested["family"],
                 "specs": harvested["specs"],
                 "free_text": " ".join(t for t in (
                     position["short_text"], position["long_text"]) if t)},
                products)
            candidates = [{
                "product_id": str(c.product_id),   # article_no alone is
                "article_no": c.article_no,        # not unique per batch
                "score": c.score,
                "layer": c.layer, "reasoning": c.reasoning,
                "chosen": c.chosen} for c in result.candidates[:3]]
            chosen = result.chosen is not None
        session.add(TenderPosition(
            document_id=document.id, notice_id=document.notice_id,
            rn=position["rn"] or None, quantity=position["quantity"],
            unit=position["unit"], short_text=position["short_text"],
            long_text=position["long_text"],
            product_family=harvested["family"],
            specs=harvested["specs"],
            harvest_reasons=harvested["reasons"],
            match=candidates,
            match_batch_id=batch.id if batch else None,
            matched_at=now if products else None,
        ))
        stats["positions"] += 1
        stats["with_family"] += harvested["family"] is not None
        for key in ("dn", "pn", "werkstoff"):
            stats[f"with_{key}"] += key in harvested["specs"]
        if chosen:
            stats["auto"] += 1
        elif candidates:
            stats["open"] += 1
        else:
            stats["unmatched"] += 1
    session.flush()
    return stats

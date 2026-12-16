"""ÖNORM A 2063 (.onlv) parser — Austria's LV exchange XML, verified
against two real production files (ÖBB + ASFINAG, ABK8-written) and the
official XSD family (namespace .../schema/A2063/2021-03-01; the 2015
edition differs only in namespace — parsed by LOCAL names throughout).

Structure facts this parser encodes (probe 2026-08-03):
  - one LV-kind element out of a 10-way choice (entwurfs-lv,
    ausschreibungs-lv, ...) shares the same body group — parsed
    generically, the kind is never assumed from the tender phase
  - hierarchy gliederung-hg|og|lg|posfrei: hg@nr > og@nr > lg@nr >
    ulg@nr > positionen > grundtextnr@nr > ungeteilteposition@mfv or
    (grundtext + folgeposition@ftnr@mfv); the position NUMBER does not
    exist flat — it is COMPOSED from the ancestor path
  - Wählbare Vorbemerkungen share the position element shape but omit
    the einheit/pzzv/lvmenge group — 26% of one real file reads like
    positions but is contract prose; presence of einheit/lvmenge is the
    load-bearing discriminator
  - texts: stichwort (or stichwort-kurz + stichwort-luecke), langtext as
    XHTML-ish p/br markup with Lücken elements; whitespace noise around
    child elements everywhere — always strip, never trust .text raw
  - lvmenge: decimal-dot, 2 dp, no separators — NOT German-formatted
"""

from decimal import Decimal, InvalidOperation

from app.tenders import safexml
from app.tenders.safexml import local_name as _local
from app.tenders.safexml import subtree_text as _subtree_text

_GROUP_TAGS = {"hg", "og", "lg", "ulg"}
_POSITION_TAGS = {"ungeteilteposition", "folgeposition", "position"}


def _child(node, name):
    return next((c for c in node if _local(c.tag) == name), None)


def _position_record(pos_node, carrier, number_parts: tuple) -> dict | None:
    """pos_node carries the ftnr/mfv attributes; carrier holds the
    pos-eigenschaften children (they may be the same element)."""
    einheit = _child(carrier, "einheit")
    lvmenge = _child(carrier, "lvmenge")
    if einheit is None and lvmenge is None:
        # Wählbare Vorbemerkung: contract prose in position clothing
        return None
    stichwort = _child(carrier, "stichwort")
    if stichwort is None:
        parts = [c for c in carrier
                 if _local(c.tag) in ("stichwort-kurz", "stichwort-luecke")]
        short = " ".join(_subtree_text(p) for p in parts) or None
    else:
        short = _subtree_text(stichwort) or None
    langtext = _child(carrier, "langtext")
    quantity = None
    if lvmenge is not None and (lvmenge.text or "").strip():
        try:
            quantity = Decimal(lvmenge.text.strip())
        except InvalidOperation:
            quantity = None
    ftnr = (pos_node.get("ftnr") or "").strip()
    mfv = (pos_node.get("mfv") or "").strip()
    rn = "".join(number_parts) + ftnr + mfv
    # pzzv (schema: choice of normalposition | wahlposition |
    # eventualposition): Wahl- and Eventualpositionen are NOT firm
    # demand — dropping the marker made every position read as ordered
    # quantity
    pos_kind = None
    pzzv = _child(carrier, "pzzv")
    if pzzv is not None:
        kind_tag = next((_local(c.tag) for c in pzzv), None)
        pos_kind = {"wahlposition": "Wahlposition",
                    "eventualposition": "Eventualposition"}.get(kind_tag)
    return {
        "rn": rn or None,
        "quantity": quantity,
        "unit": (_subtree_text(einheit) or None) if einheit is not None
        else None,
        "pos_kind": pos_kind,
        "short_text": short,
        "long_text": _subtree_text(langtext) or None
        if langtext is not None else None,
    }


def parse_onlv(payload: bytes) -> list[dict]:
    root = safexml.fromstring(payload)
    positions: list[dict] = []

    def walk(node, number_parts: tuple, base_text: str | None):
        tag = _local(node.tag)
        if tag in _GROUP_TAGS or tag == "grundtextnr":
            number_parts = number_parts + ((node.get("nr") or "").strip(),)
        if tag == "grundtextnr":
            # the grundtext is the SHARED base description of every
            # folgeposition below it — real files put the family/DN/PN
            # prose exactly there (measured: 325/333 ÖBB positions are
            # folgepositionen; dropping it lost the majority of the
            # harvestable content)
            grundtext = _child(node, "grundtext")
            if grundtext is not None:
                base_text = _subtree_text(grundtext) or None
        if tag in _POSITION_TAGS:
            free_nr = (node.get("nr") or "").strip()
            parts = (free_nr,) if free_nr else number_parts
            # the position's PROPERTIES may sit in a pos-eigenschaften
            # child or directly on the element — probe files show both.
            # Explicit None check: an existing-but-childless element is
            # FALSY today (deprecated; the semantics flip in a future
            # Python), and `or` would silently swap the carrier
            eigenschaften = _child(node, "pos-eigenschaften")
            carrier = eigenschaften if eigenschaften is not None else node
            record = _position_record(node, carrier, parts)
            if record is not None:
                if base_text:
                    own = record["long_text"]
                    record["long_text"] = (f"{base_text} {own}" if own
                                           else base_text)
                positions.append(record)
            return
        for child in node:
            walk(child, number_parts, base_text)

    walk(root, (), None)
    return positions

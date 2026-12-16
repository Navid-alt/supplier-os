"""Gap engine — deterministic, no LLM anywhere.

What counts as a gap (ratified 2026-07-18/21):
  - a REQUIRED field of the position's family with NO information at all.
    Ambiguous-but-stated values (candidate lists) are NOT gaps — resolving
    them is the matcher's job with catalog context, and asking would be
    over-asking.
  - implausible values (stated, but outside the family's validation enum —
    the DN500 trap) are flagged for VERIFICATION, never silently quoted
    and never silently "corrected".
  - a stated field read with LOW confidence is NOT a gap (principle 5 in
    the backend, 2026-09-25): the customer said it, so asking is
    over-asking. It is flagged 'unsicher' on the position instead and the
    matcher never auto-chooses on it.

A position the customer identified by an exact catalog ARTICLE NUMBER
("6 Stk Art.-Nr. 4711234567") is not asked for its specs either — the
article states them, and asking "welche Nennweite?" about a named
article is over-asking. Only the quantity is still required. The caller
marks such positions (identified_by); the matcher opens the choice if
the article contradicts anything the customer ALSO stated.

quantity is the one requirement that is a Position COLUMN, not a specs
key (the brief lists it among the required fields; measured on the
golden gap labels 2026-09-25: every labeled position states one, so
requiring it adds zero over-ask). An unparseable quantity arrives as
None and is asked for — exactly like an unparseable spec.

The engine is a pure function over (positions, requirement matrix) so the
eval can grade it against golden gaps with the ratified over-ask metric.
"""

from dataclasses import dataclass, field

COLUMN_FIELDS = ("quantity",)    # requirement rows read off the position


@dataclass(frozen=True)
class GapReport:
    missing: list = field(default_factory=list)     # [{line_no, field}]
    verify: list = field(default_factory=list)      # [{line_no, field, value, allowed}]
    unknown_family: list = field(default_factory=list)  # [line_no]

    @property
    def needs_clarification(self) -> bool:
        return bool(self.missing or self.verify or self.unknown_family)


def check_positions(positions: list[dict], matrix: dict) -> GapReport:
    """positions: [{line_no, product_family, specs, quantity}], matrix:
    {family: {field_name: {"required": bool, "rule": dict|None}}}. A
    position dict without a 'quantity' key has NO quantity — callers
    pass it explicitly, absence is never read as 'fine'."""
    missing, verify, unknown = [], [], []
    for pos in positions:
        line_no = pos["line_no"]
        family = pos.get("product_family")
        identified = bool(pos.get("identified_by"))
        if not family or family not in matrix:
            if identified:
                # the article names the product; its family row is
                # unknown here, but the quantity is never the article's
                if pos.get("quantity") is None:
                    missing.append({"line_no": line_no, "field": "quantity"})
                continue
            unknown.append(line_no)
            continue
        fields = matrix[family]
        specs = pos.get("specs") or {}
        for field_name, meta in fields.items():
            value = (pos.get(field_name) if field_name in COLUMN_FIELDS
                     else specs.get(field_name))
            if value is None:
                if meta["required"] and (field_name in COLUMN_FIELDS
                                         or not identified):
                    missing.append({"line_no": line_no, "field": field_name})
                continue
            rule = meta.get("rule") or {}
            if (rule.get("type") == "enum" and not isinstance(value, list)
                    and value not in rule.get("values", ())):
                verify.append({"line_no": line_no, "field": field_name,
                               "value": value, "allowed": rule["values"]})
    return GapReport(missing=missing, verify=verify, unknown_family=unknown)


# fields read off the position itself (columns, the family), labelled the
# same for every family — and for positions whose family is outside the
# matrix, where a lookup by family finds nothing
SPECIAL_FIELD_LABELS = {"product_family": "Produktart", "quantity": "Menge"}


def generic_labels(matrix: dict) -> dict:
    """field -> a German label from ANY family (for positions whose own
    family has no row for the field)."""
    generic = dict(SPECIAL_FIELD_LABELS)
    for fields in matrix.values():
        for name, meta in fields.items():
            generic.setdefault(name, meta.get("label_de") or name)
    return generic


def field_label(matrix: dict, family, field: str) -> str:
    """The German label of a field — never the raw key while any family
    of the matrix names it (a customer mail is written from these)."""
    if field in SPECIAL_FIELD_LABELS:
        return SPECIAL_FIELD_LABELS[field]
    meta = (matrix.get(family) or {}).get(field) or {}
    return meta.get("label_de") or generic_labels(matrix).get(field, field)


def load_matrix(session) -> dict:
    """field_requirement rows -> the matrix shape check_positions wants."""
    from sqlalchemy import select

    from app.models import FieldRequirement

    matrix: dict = {}
    for row in session.execute(select(FieldRequirement)).scalars():
        matrix.setdefault(row.product_family, {})[row.field_name] = {
            "required": row.required,
            "rule": row.validation_rule,
            "label_de": row.label_de,
        }
    return matrix

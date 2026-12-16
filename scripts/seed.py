"""Seed script — development data only, never runs in a customer deployment.

What it creates and why:
  - 1 wholesaler customer (the inquiry sender side)
  - 1 active catalog import batch with 44 valve products (DN x PN x material
    grid for Absperrklappen, plus a few Kugelhähne) — enough variety that
    the matcher (M4) has real work to do
  - the field_requirement matrix for two product families — the M3
    checklist as rows, mirroring a typical domain configuration workshop
  - 3 inquiries frozen at different pipeline stages, so UI and worker
    development always has a specimen of each state:
      #1 received      (raw message only — extraction's input)
      #2 gap_check     (extracted positions, one required field missing —
                        clarification's input)
      #3 in_review     (matched + priced draft quote — review UI's input)

Idempotent: wipes ALL rows of the tables it owns (dev DB only — re-running
it is also how test-committed rows get cleaned up).
"""

import uuid
from decimal import Decimal

from sqlalchemy import delete, select

from app.db import SessionLocal
from app.models import (
    CatalogImportBatch,
    CatalogProduct,
    Clarification,
    Correction,
    Customer,
    CustomerContact,
    CustomerDomain,
    FieldRequirement,
    FollowUp,
    InboundMessage,
    Inquiry,
    InquiryEvent,
    LlmCall,
    MatchCandidate,
    OutboundMessage,
    Position,
    PriceRule,
    Quote,
    QuoteLine,
    ReviewerNote,
)
from app.state_machine import S, create_inquiry, transition

DN_SIZES = [25, 32, 40, 50, 65, 80, 100, 125, 150, 200]
PN_CLASSES = [10, 16]
MATERIALS = {"1.4408": "Edelstahl", "GGG40": "Sphäroguss"}

# Catalogue texts per language (demo English edition, 2026-09-27): the
# SAME 44 articles — article numbers, attributes, prices, discount
# groups identical — only name and description change. 'de' is the
# default everywhere (seed, evals, tests); 'en' exists for the English
# demo, whose quotes and PDFs show these names to the customer.
CATALOG_LANGUAGES = ("de", "en")
CATALOG_TEXTS = {
    "de": {
        "material": {"1.4408": "Edelstahl", "GGG40": "Sphäroguss"},
        "klappe_name": "Absperrklappe DN{dn} PN{pn} {material}",
        "klappe_description": ("Zwischenflansch-Absperrklappe DN{dn} PN{pn}, "
                               "Scheibe {wnr}, EPDM-Manschette, T-max 120 °C"),
        "kugelhahn_name": "Kugelhahn DN{dn} PN40 Edelstahl",
        "kugelhahn_description": ("2-teiliger Kugelhahn DN{dn} PN40, 1.4408, "
                                  "IG/IG"),
    },
    "en": {
        "material": {"1.4408": "stainless steel", "GGG40": "ductile iron"},
        "klappe_name": "Butterfly valve DN{dn} PN{pn} {material}",
        "klappe_description": ("Wafer-type butterfly valve DN{dn} PN{pn}, "
                               "disc {wnr}, EPDM liner, T-max 120 °C"),
        "kugelhahn_name": "Ball valve DN{dn} PN40 stainless steel",
        "kugelhahn_description": ("2-piece ball valve DN{dn} PN40, 1.4408, "
                                  "F/F"),
    },
}
# the article whose name tells the loaded catalogue language apart
LANGUAGE_PROBE_ARTICLE = "AK-150-16-GGG40"


def _texts(lang: str) -> dict:
    if lang not in CATALOG_TEXTS:
        raise ValueError(f"unknown catalogue language {lang!r} "
                         f"(one of {', '.join(CATALOG_LANGUAGES)})")
    return CATALOG_TEXTS[lang]


def _catalog_rows(lang: str = "de"):
    texts = _texts(lang)
    rows = []
    for dn in DN_SIZES:
        for pn in PN_CLASSES:
            for wnr in MATERIALS:
                base = Decimal(45) + Decimal(dn) * Decimal("1.8")
                if wnr == "1.4408":
                    base *= Decimal("1.9")
                rows.append(dict(
                    article_no=f"AK-{dn}-{pn}-{wnr.replace('.', '')}",
                    name=texts["klappe_name"].format(
                        dn=dn, pn=pn, material=texts["material"][wnr]),
                    description=texts["klappe_description"].format(
                        dn=dn, pn=pn, wnr=wnr),
                    product_family="absperrklappe",
                    attributes={
                        "dn": dn, "pn": pn, "werkstoff": wnr,
                        "anschluss": "wafer", "t_max_c": 120,
                    },
                    list_price=base.quantize(Decimal("0.01")),
                    cost_price=(base * Decimal("0.62")).quantize(Decimal("0.01")),
                    # discount groups by material, the way supplier price
                    # files group them — scope keys for Rabattgruppe rules
                    rabattgruppe="AKE" if wnr == "1.4408" else "AKG",
                    unit="Stk",
                ))
    rows.extend(
        dict(
            article_no=f"KH-{dn}-40-14408",
            name=texts["kugelhahn_name"].format(dn=dn),
            description=texts["kugelhahn_description"].format(dn=dn),
            product_family="kugelhahn",
            attributes={"dn": dn, "pn": 40, "werkstoff": "1.4408",
                        "anschluss": "IG"},
            list_price=(Decimal(28) + Decimal(dn) * Decimal("1.1")).quantize(Decimal("0.01")),
            cost_price=((Decimal(28) + Decimal(dn) * Decimal("1.1"))
                        * Decimal("0.62")).quantize(Decimal("0.01")),
            rabattgruppe="KHE", unit="Stk",
        )
        for dn in [15, 20, 25, 32]
    )
    return rows


def build_catalog(session, batch_id, lang: str = "de"):
    # Upsert by article_no: tender_position.match JSONB records product ids
    # from live matches against this batch — ids must survive a re-seed.
    # The same upsert switches the catalogue language IN PLACE (names and
    # descriptions are the only columns that differ between languages).
    existing = {p.article_no: p for p in session.execute(
        select(CatalogProduct).where(
            CatalogProduct.import_batch_id == batch_id)).scalars()}
    products = []
    for row in _catalog_rows(lang):
        obj = existing.pop(row["article_no"], None)
        if obj is None:
            obj = CatalogProduct(import_batch_id=batch_id, **row)
            session.add(obj)
        else:
            for key, value in row.items():
                setattr(obj, key, value)
        products.append(obj)
    for stale in existing.values():
        session.delete(stale)
    return products


# Menge: the brief's required field (X6, 2026-09-25). A Position COLUMN,
# not a specs key — gap_check reads it off the row. Measured against the
# golden gap labels before adding: every labeled position states a
# quantity, so requiring it asks nothing the customer already said.
QUANTITY_RULE = {"type": "quantity", "units": ["Stk", "m", "Paar", "Satz"]}
# Betriebstemperatur (contract v4): OPTIONAL and never asked — it exists
# for the matcher's T-max check. No enum on purpose: gap_check's VERIFY
# only fires on enum rules, and a temperature question would be an ask.
TEMPERATURE_RULE = {"type": "temperature", "unit": "°C",
                    "shape": "[min_c, max_c]"}

FIELD_MATRIX = [
    # (family, field, label_de, required, rule, sort)
    ("absperrklappe", "quantity", "Menge", True, QUANTITY_RULE, 0),
    ("absperrklappe", "dn", "Nennweite (DN)", True,
     {"type": "enum", "values": DN_SIZES}, 1),
    ("absperrklappe", "pn", "Druckstufe (PN)", True,
     {"type": "enum", "values": PN_CLASSES}, 2),
    ("absperrklappe", "werkstoff", "Werkstoff", True,
     {"type": "lookup", "table": "material_synonyms"}, 3),
    ("absperrklappe", "anschluss", "Anschlussart", False,
     {"type": "enum", "values": ["wafer", "lug", "flansch"]}, 4),
    ("absperrklappe", "medium", "Medium", False, {"type": "text"}, 5),
    # Commercial expectation, not a matching spec — but extracted, confidence-
    # scored, corrected and graded through the same per-position machinery.
    # Decided 2026-07-18: per-position, optional; the quote layer derives an
    # inquiry-level deadline as the earliest position date when it needs one.
    ("absperrklappe", "liefertermin", "Liefertermin", False,
     {"type": "date"}, 6),
    ("absperrklappe", "temperatur", "Betriebstemperatur", False,
     TEMPERATURE_RULE, 7),
    ("kugelhahn", "quantity", "Menge", True, QUANTITY_RULE, 0),
    ("kugelhahn", "dn", "Nennweite (DN)", True,
     {"type": "enum", "values": [15, 20, 25, 32, 40, 50]}, 1),
    ("kugelhahn", "pn", "Druckstufe (PN)", True,
     {"type": "enum", "values": [16, 25, 40, 63]}, 2),
    ("kugelhahn", "werkstoff", "Werkstoff", True,
     {"type": "lookup", "table": "material_synonyms"}, 3),
    ("kugelhahn", "anschluss", "Anschlussart", True,
     {"type": "enum", "values": ["IG", "AG", "flansch", "schweiss"]}, 4),
    ("kugelhahn", "liefertermin", "Liefertermin", False, {"type": "date"}, 5),
    ("kugelhahn", "temperatur", "Betriebstemperatur", False,
     TEMPERATURE_RULE, 6),
    # the extractor reads medium for every family (contract v1+); the
    # Kugelhahn matrix simply never listed it — optional, never asked
    ("kugelhahn", "medium", "Medium", False, {"type": "text"}, 7),
]


# Every table of the inquiry side, in FK order. The seed and the demo
# reset (scripts/demo.py) share this ONE wipe: catalog imports, tender
# data, the evidence library, golden cases, eval runs and KPI snapshots
# are never in it.
INQUIRY_SIDE_MODELS = (
    FollowUp, QuoteLine, Quote, MatchCandidate, OutboundMessage,
    Clarification, Correction, LlmCall, Position, InquiryEvent,
    ReviewerNote, InboundMessage, Inquiry, FieldRequirement, PriceRule, CustomerContact,
    CustomerDomain, Customer)
SEED_BATCH_FILENAME = "katalog_2026_07.xlsx"


def wipe_inquiry_side(session) -> None:
    """Delete every row of the inquiry side (dev/demo DB only)."""
    for model in INQUIRY_SIDE_MODELS:
        statement = delete(model)
        if model is LlmCall:
            # only the calls tied to the inquiries wiped here — eval
            # and tender calls (inquiry_id NULL) are the observability
            # record of live qualification runs; wiping them made
            # every past live output unrecoverable
            statement = statement.where(LlmCall.inquiry_id.is_not(None))
        session.execute(statement)


def _seed_batch(session):
    return session.execute(
        select(CatalogImportBatch).where(
            CatalogImportBatch.source_filename == SEED_BATCH_FILENAME)
    ).scalars().first()


def ensure_seed_catalog(session, lang: str = "de"):
    """The seed batch, refreshed IN PLACE and active -> (batch, products).
    Never wiped: real imported batches (DATANORM etc.) coexist since
    2026-07-28, and live tender_position rows pin batch and product ids
    from matches that ran against this batch — delete+recreate would
    break those pins. `lang` picks the catalogue texts (CATALOG_TEXTS);
    a re-run with another language renames the same rows."""
    _texts(lang)
    batch = _seed_batch(session)
    if batch is None:
        batch = CatalogImportBatch(
            source_filename=SEED_BATCH_FILENAME, active=True,
        )
        session.add(batch)
        session.flush()
    else:
        batch.active = True
    products = build_catalog(session, batch.id, lang)
    batch.row_count = len(products)
    return batch, products


def catalog_language(session) -> str | None:
    """Which language the seed catalogue currently carries — read off the
    probe article's name, so the answer is always what the quotes would
    print. None: no seed batch, or names that match no language (a
    hand-edited row)."""
    batch = _seed_batch(session)
    if batch is None:
        return None
    product = session.execute(
        select(CatalogProduct).where(
            CatalogProduct.import_batch_id == batch.id,
            CatalogProduct.article_no == LANGUAGE_PROBE_ARTICLE)
    ).scalars().first()
    if product is None:
        return None
    for lang in CATALOG_LANGUAGES:
        expected = next(row["name"] for row in _catalog_rows(lang)
                        if row["article_no"] == LANGUAGE_PROBE_ARTICLE)
        if product.name == expected:
            return lang
    return None


def add_field_matrix(session) -> None:
    session.add_all([
        FieldRequirement(
            product_family=f, field_name=n, label_de=lbl,
            required=r, validation_rule=v, sort_order=s,
        )
        for f, n, lbl, r, v, s in FIELD_MATRIX
    ])


def seed():
    session = SessionLocal()
    try:
        # wipe in FK order (dev convenience, guarded by fixed seed names)
        wipe_inquiry_side(session)
        customer = Customer(
            name="Bauhaus Installationstechnik GmbH",
            erp_customer_no="10023",
            default_email_domain="bauhaus-installationen.example",
        )
        session.add(customer)
        session.flush()
        # exact-contact demo: a freemail address never domain-matches,
        # only this contact row binds it to the customer
        session.add(CustomerContact(
            customer_id=customer.id, email="pichler.bauhaus@gmx.at",
            name="H. Pichler"))

        batch, products = ensure_seed_catalog(session)
        add_field_matrix(session)

        session.add(PriceRule(
            name="Stammkunden-Rabatt Bauhaus", rule_type="customer_discount",
            params={"discount_pct": 12}, customer_id=customer.id,
        ))

        # ------ Inquiry 1: freshly received ------
        i1 = create_inquiry(
            session, actor="worker:intake",
            sender_email="einkauf@bauhaus-installationen.example",
            customer_id=customer.id)
        session.add(InboundMessage(
            inquiry_id=i1.id,
            sender_email="einkauf@bauhaus-installationen.example",
            subject="Anfrage Absperrklappen BV Linz-Süd",
            body_text=(
                "Sehr geehrte Damen und Herren,\n\n"
                "für unser Bauvorhaben Linz-Süd benötigen wir:\n"
                "20 Stk Absperrklappen DN50 PN16, Edelstahl\n"
                "8 Stk Absperrklappen DN80 PN16, Edelstahl\n\n"
                "Lieferung bis KW 32. Bitte um Angebot.\n\nMfG, H. Pichler"
            ),
            message_id_header=f"<{uuid.uuid4()}@bauhaus.example>",
        ))

        # ------ Inquiry 2: extracted, one required field missing ------
        i2 = create_inquiry(
            session, actor="worker:intake",
            sender_email="p.moser@bauhaus-installationen.example",
            customer_id=customer.id, product_family="absperrklappe")
        for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
            transition(session, i2, to, actor="worker:seed")
        session.add(InboundMessage(
            inquiry_id=i2.id,
            sender_email="p.moser@bauhaus-installationen.example",
            subject="AW: Klappen für Heizungsstrang",
            body_text=("Hallo, brauchen noch 12 Absperrklappen DN65 "
                       "für den Heizungsstrang, PN16 reicht. LG Moser"),
            message_id_header=f"<{uuid.uuid4()}@bauhaus.example>",
        ))
        session.add(Position(
            inquiry_id=i2.id, line_no=1, quantity=Decimal(12), unit="Stk",
            free_text="12 Absperrklappen DN65 für den Heizungsstrang, PN16",
            product_family="absperrklappe",
            specs={"dn": 65, "pn": 16},              # werkstoff: missing
            confidence={"dn": 0.97, "pn": 0.94},
        ))
        session.add(Clarification(
            inquiry_id=i2.id, round_no=1,
            missing_fields=[{"line_no": 1, "field": "werkstoff"}],
            status="draft",
            draft_email=("Hallo Herr Moser,\n\ndanke für Ihre Anfrage. Für ein "
                         "belastbares Angebot fehlt uns noch der gewünschte "
                         "Werkstoff der Klappenscheibe (z. B. Edelstahl 1.4408 "
                         "oder Sphäroguss GGG40). Heizungswasser spricht meist "
                         "für GGG40.\n\nBeste Grüße"),
        ))

        # ------ Inquiry 3: matched, priced, sitting in review ------
        i3 = create_inquiry(
            session, actor="worker:intake",
            sender_email="einkauf@bauhaus-installationen.example",
            customer_id=customer.id, product_family="absperrklappe")
        for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING,
                   S.PRICING, S.IN_REVIEW):
            transition(session, i3, to, actor="worker:seed")
        session.add(InboundMessage(
            inquiry_id=i3.id,
            sender_email="einkauf@bauhaus-installationen.example",
            subject="Anfrage DN100 Klappe",
            body_text=("Bitte Angebot: 5 Stück Absperrklappe DN100 PN16, "
                       "GGG40, Wafer. Danke!"),
            message_id_header=f"<{uuid.uuid4()}@bauhaus.example>",
        ))
        p3 = Position(
            inquiry_id=i3.id, line_no=1, quantity=Decimal(5), unit="Stk",
            free_text="5 Stück Absperrklappe DN100 PN16, GGG40, Wafer",
            product_family="absperrklappe",
            specs={"dn": 100, "pn": 16, "werkstoff": "GGG40",
                   "anschluss": "wafer"},
            confidence={"dn": 0.99, "pn": 0.97, "werkstoff": 0.96,
                        "anschluss": 0.91},
        )
        session.add(p3)
        session.flush()
        target = next(p for p in products
                      if p.attributes.get("dn") == 100
                      and p.attributes.get("pn") == 16
                      and p.attributes.get("werkstoff") == "GGG40")
        session.add(MatchCandidate(
            position_id=p3.id, product_id=target.id, rank=1, score=1.0,
            layer="rule", chosen=True,
            reasoning="DN100 ✓  PN16 ✓  Werkstoff GGG40 ✓  Anschluss wafer ✓",
        ))
        q = Quote(inquiry_id=i3.id, version=1, status="draft",
                  currency="EUR")
        session.add(q)
        session.flush()
        unit = target.list_price
        disc = Decimal("12.00")
        line_total = (unit * (1 - disc / 100) * 5).quantize(Decimal("0.01"))
        session.add(QuoteLine(
            quote_id=q.id, position_id=p3.id, product_id=target.id,
            quantity=Decimal(5), unit_price=unit, discount_pct=disc,
            line_total=line_total,
            # the engine's own applied_rules shape, so the review page
            # shows the seeded specimen like any priced line
            applied_rules={
                "rules": [{"rule": "Stammkunden-Rabatt Bauhaus",
                           "type": "customer_discount", "pct": 12.0,
                           "scope": "all", "scope_value": None,
                           "version": 1,
                           "note": "Stammkunden-Rabatt Bauhaus: 12 %"}],
                "alerts": [],
                "margin_floor": {"pct": 15.0, "source": "Standard"},
                "match": {"layer": "rule", "chosen": True,
                          "reasoning": "DN100 ✓  PN16 ✓  Werkstoff GGG40 ✓  "
                                       "Anschluss wafer ✓"}},
        ))
        q.total_net = line_total

        session.commit()
        print(f"seeded: 1 customer, {len(products)} products, "
              f"{len(FIELD_MATRIX)} field requirements, 3 inquiries")
    finally:
        session.close()


if __name__ == "__main__":
    seed()

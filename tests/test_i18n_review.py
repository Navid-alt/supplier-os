"""Drift guards for the English review edition (ui/src/i18n/review.ts).

The review page shows backend-produced German phrases verbatim (match
reasoning, applied price rules and alerts, gap/park/revision texts,
follow-up outcomes, intake flags). Behind the language switch they are
translated at display time by registered phrase rules — deterministic
regex substitution of that finite vocabulary, never a rewrite. These
tests replay the rules (Python re) over phrases the Python modules
actually produce, so a reworded backend phrase, or a rule that no longer
matches it, fails here instead of leaking German into the English UI.
Pure file scan + pure functions, no DB."""

import json
import pathlib
import re
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src"
RULES_TS = UI / "i18n" / "review.ts"
SCAFFOLD_TS = UI / "i18n" / "index.ts"

# one phrase rule: [/pattern/flags, "replacement"]
RULE_RE = re.compile(
    r"""\[\s*/((?:\\.|[^/\\])+)/([a-z]*)\s*,\s*("(?:\\.|[^"\\])*")\s*\]""",
    re.S)
# one dictionary entry: key: { de: "...", en: "..." }
ENTRY_RE = re.compile(
    r"""^\s*("?)([A-Za-z0-9_.]+)\1:\s*\{\s*de:\s*("(?:\\.|[^"\\])*"),\s*"""
    r"""en:\s*("(?:\\.|[^"\\])*"),?\s*\}""", re.M)


def _source_without_comments() -> str:
    lines = RULES_TS.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.strip().startswith("//"))


def phrase_rules() -> list:
    text = _source_without_comments()
    body = text.split("registerPhrases([", 1)[1]
    rules = []
    for pattern, flags, replacement in RULE_RE.findall(body):
        assert "g" in flags, f"phrase rule without the global flag: /{pattern}/"
        py_replacement = re.sub(r"\$(\d+)", r"\\g<\1>", json.loads(replacement))
        rules.append((re.compile(pattern), py_replacement))
    return rules


def dictionary() -> dict:
    text = RULES_TS.read_text(encoding="utf-8")
    body = text.split("registerMessages(\"review\", {", 1)[1]
    body = body.split("\n});", 1)[0]
    entries = {}
    for _q, key, de, en in ENTRY_RE.findall(body):
        entries[key] = (json.loads(de), json.loads(en))
    return entries


RULES = phrase_rules()
DICT = dictionary()


def translate(text: str) -> str:
    out = text
    for pattern, replacement in RULES:
        out = pattern.sub(replacement, out)
    return out


# German markers that must never survive translation of a backend phrase
# (data — names, article numbers, units — carries none of these)
GERMAN = (
    "ä", "ö", "ü", "Ä", "Ö", "Ü", "ß",
    "Auswahl", "offen", "Artikelnummer", "Kunde ", "Kunden", "Menge",
    "Werkstoff", "Anschluss", " nicht ", "keine ", "kein ", "ersetzt",
    "aktuell", "Rabatt", "Regel", "Angebot", "Anfrage", "Absender", "Stufe",
    "Staffel", "erkannt", "Kandidat", "ausgeschlossen", "passt", "deckt",
    "erfüllt", "Tippfehler", "Konfidenz", "Katalog", "bepreist", "Familie",
    "Frist", "verworfen", "erledigt", "freigegeben", "geantwortet", "gewonnen",
    "verloren", "Vorlage", "Empfänger", "Eskalation", "Weiterleitung",
    "zuordnen", "Bezug", "Nennweite", "Druckstufe", "Betriebstemperatur",
    "Liefertermin", "Produktart", " bis ", "Sortiment", "Textähnlichkeit",
    "unterscheidet", "Variante", "nennt", "im Text", "Zahl", "Bereich",
    "gehört", "eindeutig", "wertet", "greift", "hätte", "zuletzt", "Median ",
    "weicht", "Korrektur", "Erfassung", "bleibt", "entfällt", "zugeordnet",
    "eingeplant", "Zustellung", "Postfach", "Warteschlange", "Entwürfe",
    "Englisch", "Deutsch", "Suchen", "gefunden", "ist intern",
)


def assert_english(text: str, translated: str) -> None:
    hit = next((m for m in GERMAN if m in translated), None)
    assert hit is None, (f"German survived the phrase rules ({hit!r}):\n"
                         f"  de: {text}\n  en: {translated}")


# --------------------------------------------------------------------------
# corpus: what the Python modules produce
# --------------------------------------------------------------------------

def _product(pid, article_no, name, family, attrs, description=None):
    return {"id": pid, "article_no": article_no, "name": name,
            "product_family": family, "attributes": attrs,
            "description": description}


def matcher_phrases() -> list:
    from app.matching import MatchingRules, match_position

    rules = MatchingRules()
    out = []
    # open attribute set with an uncertain reading and a named
    # discriminator (sub-variant attribute the customer never stated)
    products = [
        _product(1, "AK-100-16-A", "Absperrklappe DN100 PN16", "absperrklappe",
                 {"dn": 100, "pn": 16, "werkstoff": "GGG40", "sieb": "fein"}),
        _product(2, "AK-100-16-B", "Absperrklappe DN100 PN16", "absperrklappe",
                 {"dn": 100, "pn": 16, "werkstoff": "GGG40", "sieb": "grob"}),
    ]
    position = {"line_no": 1, "product_family": "absperrklappe",
                "specs": {"dn": 100, "pn": 16, "werkstoff": "GGG40"},
                "uncertain": {"pn": 0.8, "dn": None}, "free_text": None}
    out += [c.reasoning for c in match_position(position, products, rules)
            .candidates]
    # conjunctive / exclusive / candidate-set lists, product-side list
    products = [
        _product(3, "KH-25-1040", "Kugelhahn DN25 PN10/40", "kugelhahn",
                 {"dn": 25, "pn": [10, 40], "werkstoff": "1.4408",
                  "anschluss": "IG"}),
    ]
    position = {"line_no": 2, "product_family": "kugelhahn",
                "specs": {"dn": 25, "pn": [10, 40],
                          "werkstoff": ["1.4404", "1.4408"],
                          "anschluss": ["IG", "AG"]},
                "uncertain": {}, "free_text": None}
    out += [c.reasoning for c in match_position(position, products, rules)
            .candidates]
    position["specs"] = {"dn": 25, "pn": 40, "werkstoff": "1.4408"}
    out += [c.reasoning for c in match_position(position, products, rules)
            .candidates]
    # temperature: excluded, met, unknown
    products = [
        _product(4, "AK-100-16-14408", "Absperrklappe DN100 PN16 Edelstahl",
                 "absperrklappe",
                 {"dn": 100, "pn": 16, "werkstoff": "1.4408",
                  "t_max_c": "120 °C"}),
        _product(5, "AK-100-16-X", "Absperrklappe DN100 PN16 Sonder",
                 "absperrklappe", {"dn": 100, "pn": 16, "werkstoff": "1.4408"}),
    ]
    for stated in ((None, 140), (None, 90)):
        position = {"line_no": 3, "product_family": "absperrklappe",
                    "specs": {"dn": 100, "pn": 16, "werkstoff": "1.4408",
                              "temperatur": list(stated)},
                    "uncertain": {}, "free_text": None}
        out += [c.reasoning for c in match_position(position, products, rules)
                .candidates]
    # article numbers: exact with a contradiction, and a typo proposal
    products = [
        _product(6, "AK-80-16-GGG40", "Absperrklappe DN80 PN16 Sphäroguss",
                 "absperrklappe", {"dn": 80, "pn": 16, "werkstoff": "GGG40"}),
        _product(7, "AK-80-10-GGG40", "Absperrklappe DN80 PN10 Sphäroguss",
                 "absperrklappe", {"dn": 80, "pn": 10, "werkstoff": "GGG40"}),
    ]
    for text in ("6 Stk Absperrklappe DN80 PN10 GGG40, Art.-Nr. AK-80-16-GGG40",
                 "6 Stk Absperrklappe DN80 PN10 GGG40, Art.-Nr. AK-80-16-GGG04"):
        position = {"line_no": 4, "product_family": "absperrklappe",
                    "specs": {"dn": 80, "pn": 10, "werkstoff": "GGG40"},
                    "uncertain": {}, "free_text": text}
        out += [c.reasoning for c in match_position(position, products, rules)
                .candidates]
    # fuzzy text fallback (ASCII product name: data is not what the rules
    # translate, and the German-marker scan below must not trip on it)
    products = [_product(8, "SV-1", "Strainer DN50 PN16", "schmutzfaenger",
                         {"dn": 50})]
    position = {"line_no": 5, "product_family": "schmutzfaenger",
                "specs": {"pn": 16}, "uncertain": {},
                "free_text": "Strainer DN50 PN16"}
    out += [c.reasoning for c in match_position(position, products, rules)
            .candidates]
    return out


def _rule(rule_type, pct, name, customer_id=None, min_qty=None, **scope):
    params = {"discount_pct": pct, **scope}
    if min_qty is not None:
        params["min_qty"] = min_qty
    return SimpleNamespace(rule_type=rule_type, params=params,
                           customer_id=customer_id, active=True, name=name,
                           version=1)


def pricing_phrases() -> list:
    from app.pricing import Cost, discount_history_alert, evaluate_guards, price_line

    product = SimpleNamespace(list_price=Decimal("450.00"),
                              cost_price=Decimal("265.05"),
                              article_no="AK-100-16-14408", rabattgruppe="AKE",
                              product_family="absperrklappe")
    out = []
    # base discount replaced by a discount group, quantity tier on top
    rules = [_rule("customer_discount", 10, "Stammrabatt Brunner",
                   customer_id="c1"),
             _rule("customer_discount", 20, "Rabattgruppe AKE",
                   customer_id="c1", rabattgruppe="AKE"),
             # a name carrying 'staffel' stays as named (never 'Staffel
             # Staffel …'); one without gets the 'Staffel ' prefix
             _rule("quantity_break", Decimal("2.5"), "Volumenstaffel Klappen",
                   customer_id="c1", min_qty=5),
             _rule("quantity_break", 4, "Klappen 20+", customer_id="c1",
                   min_qty=20)]
    for quantity in (8, 25):
        priced = price_line(product, quantity, rules, customer_id="c1",
                            margin_floor_pct=24.0)
        out += [r["note"] for r in priced.applied_rules["rules"]]
        out += [a.get("note") or "" for a in priced.alerts]
    # generic Aktion outranking a negotiated condition -> precedence alert
    rules = [_rule("customer_discount", 10, "Stammrabatt Steiner",
                   customer_id="c1"),
             _rule("customer_discount", 25, "Aktion Herbst",
                   rabattgruppe="AKE"),
             _rule("quantity_break", 3, "Projekt-Tier", customer_id="c1",
                   min_qty=2),
             _rule("quantity_break", 5, "Herbststaffel", min_qty=4,
                   rabattgruppe="AKE")]
    priced = price_line(product, 6, rules, customer_id="c1")
    out += [r["note"] for r in priced.applied_rules["rules"]]
    out += [a.get("note") or "" for a in priced.alerts]
    # a rule type the engine does not evaluate, and a malformed parameter
    rules = [SimpleNamespace(rule_type="surcharge", params={"pct": 3},
                             customer_id=None, active=True, name="Zoll",
                             version=1),
             _rule("customer_discount", "abc", "Kaputt"),
             _rule("customer_discount", 150, "Zuviel")]
    priced = price_line(product, 1, rules)
    out += [a.get("note") or "" for a in priced.alerts]
    # guards with a named floor and a cost source
    out += [a.get("note") or "" for a in evaluate_guards(
        Decimal("342.00"), Decimal("24.00"), product, 24.0, 20.0,
        cost=Cost(Decimal("265.05"), "Katalog"),
        floor_source="Mindestmarge Edelstahl-Klappen")]
    # discount history: same figures, and a spread with a median
    when = datetime(2026, 9, 1, tzinfo=timezone.utc)
    history = [SimpleNamespace(sent_at=when, ref=str(i), pct=Decimal("8"),
                               article_no="AK-100-16-14408", rabattgruppe="AKE",
                               family="absperrklappe") for i in range(3)]
    out.append(discount_history_alert(history, product, 12)["note"])
    history = [SimpleNamespace(sent_at=when, ref=str(i), pct=Decimal(p),
                               article_no="OTHER", rabattgruppe="AKE",
                               family="absperrklappe")
               for i, p in enumerate(("8", "10.5", "12"))]
    out.append(discount_history_alert(history, product, 20)["note"])
    history = [SimpleNamespace(sent_at=when, ref="1", pct=Decimal("8"),
                               article_no="OTHER", rabattgruppe="X",
                               family="absperrklappe")]
    out.append(discount_history_alert(history, product, 20)["note"])
    history = [SimpleNamespace(sent_at=when, ref="1", pct=Decimal("8"),
                               article_no="OTHER", rabattgruppe="X",
                               family="kugelhahn")]
    out.append(discount_history_alert(history, product, 20)["note"])
    return [text for text in out if text]


def quoting_phrases() -> list:
    from app.quoting import pricing_blocker

    product = SimpleNamespace(list_price=None, article_no="AK-1")
    return [
        pricing_blocker(SimpleNamespace(quantity=None), None, None)["note"],
        pricing_blocker(SimpleNamespace(quantity=1), None, None, excluded=2)
        ["note"],
        pricing_blocker(SimpleNamespace(quantity=1), object(), product)["note"],
    ]


def review_phrases() -> list:
    from app.gap_check import SPECIAL_FIELD_LABELS, field_label
    from app.review import PARKED_LABELS, revision_notes

    matrix = {"absperrklappe": {
        "dn": {"label_de": "Nennweite (DN)"},
        "pn": {"label_de": "Druckstufe (PN)"},
        "werkstoff": {"label_de": "Werkstoff"},
        "anschluss": {"label_de": "Anschlussart"},
        "medium": {"label_de": "Medium"},
        "liefertermin": {"label_de": "Liefertermin"},
        "temperatur": {"label_de": "Betriebstemperatur"}}}
    out = list(PARKED_LABELS.values())
    out.append("Keine eigenen Positionen — die Anfrage verweist auf ein "
               "früheres Angebot")
    out += [field_label(matrix, "absperrklappe", f)
            for f in matrix["absperrklappe"]]
    out += list(SPECIAL_FIELD_LABELS.values())
    now = datetime(2026, 9, 27, tzinfo=timezone.utc)
    positions = [SimpleNamespace(line_no=1, product_family="absperrklappe")]
    events = [
        SimpleNamespace(actor="worker:extraction", created_at=now, detail={
            "revision": True, "vanished_positions": [2],
            "replaced_reviewer_values": [
                {"line_no": 1, "field": "pn", "reading": "16",
                 "reviewer": "10"}],
            "kept_reviewer_values": [{"line_no": 1, "field": "werkstoff"}]}),
        SimpleNamespace(actor="worker:pricing", created_at=now,
                        detail={"overrides_dropped": [1]}),
    ]
    out += revision_notes(events, positions, matrix)
    return out


def followup_phrases() -> list:
    from app.followups import _STATUS_REASON, REASON_REPLY, outcome_label, status_reason

    out = [REASON_REPLY, *_STATUS_REASON.values(),
           status_reason("in_review"), status_reason("gap_check"),
           outcome_label("approved by anna@example.com"),
           outcome_label("reply_received"), outcome_label("inquiry lost"),
           "erledigt: anna@example.com", "verworfen: anna@example.com",
           "keine Vorlage für diesen Kontakt",
           "nur in der App — Empfänger nicht freigegeben",
           "nur in der App — kein freigebender Prüfer bekannt",
           "nur in der App — Prüfer nicht mehr berechtigt",
           "nur in der App — keine Eskalationsadresse konfiguriert",
           "nur in der App — Empfänger wäre der Kunde",
           "nicht eingeplant: TimeoutError"]
    return out


def intake_phrases() -> list:
    from app.intake import (
        FLAG_FORWARD_NO_ORIGIN,
        FLAG_INTERNAL_SENDER,
        FLAG_NO_SENDER,
        unmailable_reason,
    )
    from app.language import LANGUAGE_FLAGS
    from app.references import reference_note

    previous = SimpleNamespace(
        id="0f3a9b2c-0000-0000-0000-000000000000",
        created_at=datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc))
    quote = SimpleNamespace(version=2)
    return [FLAG_NO_SENDER, FLAG_FORWARD_NO_ORIGIN, FLAG_INTERNAL_SENDER,
            *LANGUAGE_FLAGS.values(), unmailable_reason(None),
            "Absender m.gruber@alpenarmatur.example.at ist intern",
            "Absender-Domain example.at ist 2 Kunden zugeordnet — Kunde "
            "manuell zuordnen",
            reference_note(previous, quote),
            "Bezug auf frühere Anfrage, aber keine gefunden — kein Kunde/"
            "Absender zum Suchen"]


def display_values() -> list:
    from app.normalization import format_temperatur
    return [format_temperatur([None, 90]), format_temperatur([10, 90.5]),
            format_temperatur([-10, None]), format_temperatur([120, 120])]


CORPUS = {
    "matching": matcher_phrases,
    "pricing": pricing_phrases,
    "quoting": quoting_phrases,
    "review": review_phrases,
    "followups": followup_phrases,
    "intake": intake_phrases,
    "display": display_values,
}


# --------------------------------------------------------------------------
# tests
# --------------------------------------------------------------------------

def test_rules_and_dictionary_parse():
    assert len(RULES) > 80
    assert len(DICT) > 150
    for key, (de, en) in DICT.items():
        assert de and en, key


@pytest.mark.parametrize("area", sorted(CORPUS))
def test_backend_phrases_translate_to_english(area):
    phrases = CORPUS[area]()
    assert phrases, area           # the corpus must see the real emitters
    for text in phrases:
        assert_english(text, translate(text))


def test_matcher_corpus_covers_the_reasoning_shapes():
    """The synthetic scenarios must actually reach every reasoning shape
    the rules exist for, or the guard above proves nothing."""
    joined = "\n".join(matcher_phrases())
    for marker in ("Kandidaten — Auswahl offen", "unsicher erkannt:",
                   "unterscheidet sich:", "(deckt ", "einzige Übereinstimmung",
                   "Variante unbestätigt", "(erfüllt ", "ausgeschlossen: T-max",
                   "T-max nicht im Katalog", " ≥ ", "exakt", "passt nicht zu",
                   "(Artikel: ", "Tippfehler", "Textähnlichkeit"):
        assert marker in joined, marker


def test_pricing_corpus_covers_the_note_shapes():
    joined = "\n".join(pricing_phrases())
    for marker in ("Stammrabatt", "Rabattgruppe", " ersetzt ", "staffel",
                   "allgemeine Regel", "Kundenkondition", "NICHT angewendet",
                   "Kunde erhielt zuletzt", "Median", "(dieser Artikel",
                   "(Rabattgruppe", "(Familie", "(alle Artikel"):
        assert marker in joined, marker


def test_numbers_and_identifiers_pass_through():
    """Names, article numbers, values and units are data: the rules touch
    only the German words around them (decimal commas excepted)."""
    text = ("Artikelnummer ähnlich: „AK-80-16-GGG04“ ↔ AK-80-16-GGG40 "
            "(Tippfehler?), passt nicht zu PN 10 (Artikel: PN 16) ✗ — "
            "Auswahl offen")
    assert translate(text) == (
        "Article number similar: “AK-80-16-GGG04” ↔ AK-80-16-GGG40 (typo?), "
        "does not match PN 10 (article: PN 16) ✗ — selection open")
    assert translate("dn=150 ✓ pn=16 ✓ werkstoff=GGG40 ✓ anschluss=wafer ✓") \
        == "dn=150 ✓ pn=16 ✓ werkstoff=GGG40 ✓ anschluss=wafer ✓"
    assert translate("Rabattgruppe AKE: 20 % ersetzt Stammrabatt Brunner 10 %") \
        == "Discount group AKE: 20 % replaces Base discount Brunner 10 %"
    assert translate("Kunde erhielt zuletzt 3× 8 % (dieser Artikel) — "
                     "aktuell 12,5 %") \
        == "Customer last received 3× 8 % (this article) — currently 12.5 %"
    assert translate("T-max 120,5 °C < 140 °C ✗") == "T-max 120.5 °C < 140 °C ✗"
    assert translate("unsicher erkannt: dn (0,80), pn (ohne Konfidenz)") \
        == "uncertain reading: dn (0.80), pn (no confidence)"
    assert translate("10 bis 90,5 °C") == "10 to 90.5 °C"
    # a Werkstoffnummer keeps its point, a name keeps its words
    assert translate("werkstoff=1.4408 ✓  (2 Kandidaten — Auswahl offen)") \
        == "werkstoff=1.4408 ✓  (2 candidates — selection open)"


def test_german_dictionary_matches_the_backend_labels():
    """The German side is the product's wording: statuses as the backend
    names them, every inquiry status covered (the state machine is the
    source of truth)."""
    from app.followups import _STATUS_DE
    from app.models import INQUIRY_STATUSES

    for status in INQUIRY_STATUSES:
        assert f"inquiry.{status}" in DICT, status
    for status, german in _STATUS_DE.items():
        assert DICT[f"inquiry.{status}"][0] == german, status
    assert DICT["approveSend"][0] == "Freigeben & senden"
    assert DICT["missingTitle"][0] == "Für ein belastbares Angebot fehlen:"


def test_every_translation_key_used_in_the_review_files_exists():
    """A typo in a t() key would render as the key itself."""
    files = [UI / "pages" / "Review.tsx", UI / "reviewApi.ts",
             UI / "labels.ts", UI / "components" / "alertText.ts",
             UI / "components" / "specFormat.ts"]
    files += [UI / "components" / f"{name}.tsx" for name in (
        "GapPanel", "PriceDetails", "FollowupCard", "ClarificationCard",
        "ClarificationRequest", "ConfirmDialog", "Uncertainty",
        "DeliveryAddress", "QuoteExport", "ReplyProposal", "OutcomePicker",
        "OriginalInquiry", "PositionCard", "ReviewAuditTrail")]
    literal = re.compile(r"""t\(\s*["']review\.([A-Za-z0-9_.]+)["']""")
    dynamic = re.compile(r"""t\(\s*`review\.([A-Za-z0-9_.]+)\.\$\{""")
    picked = re.compile(r"""pick\("([a-z]+)",\s*\[([^\]]*)\]""", re.S)
    seen = 0
    for path in files:
        text = path.read_text(encoding="utf-8")
        for key in literal.findall(text):
            assert key in DICT, f"{path.name}: review.{key}"
            seen += 1
        for prefix in dynamic.findall(text):
            assert any(k.startswith(prefix + ".") for k in DICT), \
                f"{path.name}: review.{prefix}.*"
        for namespace, members in picked.findall(text):
            for member in re.findall(r'"([A-Za-z_]+)"', members):
                assert f"{namespace}.{member}" in DICT, \
                    f"{path.name}: review.{namespace}.{member}"
    assert seen > 100


def test_scaffold_is_the_shared_runtime():
    """ui/src/i18n/index.ts is the shared scaffold every UI area copies
    unchanged: the exports the review area relies on must be there."""
    text = SCAFFOLD_TS.read_text(encoding="utf-8")
    for export in ("registerMessages", "registerPhrases", "getLang",
                   "setLang", "export function t(", "export function tp(",
                   "export const fmt"):
        assert export in text, export


def test_backend_text_on_the_review_page_goes_through_tp():
    """Every rendering of a backend phrase is wrapped in tp(): match
    reasoning, applied rules, gap labels/values, park label, revision
    notes, follow-up outcomes."""
    review = (UI / "pages" / "Review.tsx").read_text(encoding="utf-8")
    position = (UI / "components" / "PositionCard.tsx").read_text(
        encoding="utf-8")
    assert "tp(c.reasoning)" in position
    assert "tp(note)" in review
    assert "{c.reasoning}" not in review and "{c.reasoning}" not in position
    price = (UI / "components" / "PriceDetails.tsx").read_text(encoding="utf-8")
    assert "tp(r.note)" in price
    gap = (UI / "components" / "GapPanel.tsx").read_text(encoding="utf-8")
    assert "tp(g.label)" in gap and "tp(parked.label)" in gap
    followup = (UI / "components" / "FollowupCard.tsx").read_text(encoding="utf-8")
    assert "tp(f.outcome)" in followup
    request = (UI / "components" / "ClarificationRequest.tsx").read_text(
        encoding="utf-8")
    assert "tp(f.label)" in request

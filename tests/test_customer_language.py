"""English edition — customer-facing output in the customer's language.
inquiry.language == 'en' drives the clarification draft context, the mail
wrappers, the follow-up templates, the quote mail and the quote PDF; German is the default and byte for
byte what it was ('de', 'other', unsure). Internal staff mails stay
German. Pure checks first, then the DB-backed flows (auto-skip without
a database)."""

import io
import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

import app.mailer as mailer_mod
from app.auth import SESSION_COOKIE, make_session_token
from app.config import Settings, settings
from app.customer_language import (
    all_closings,
    customer_language,
    fmt_date,
    fmt_money,
    fmt_pct,
    fmt_qty,
    unit_label,
)
from app.drafting import (
    DEFAULT_SUBJECT,
    FIELD_LABELS_EN,
    UNKNOWN_FAMILY_QUESTION,
    DraftResult,
    question_label,
)
from app.followups import (
    CUSTOMER_SUBJECTS,
    CUSTOMER_TEMPLATES,
    customer_subject,
    customer_touch_count,
)
from app.gap_check import GapReport
from app.mailer import SIGNATURE, SIGNATURES, _with_signature
from app.models import (
    Clarification,
    FollowUp,
    InboundMessage,
    Inquiry,
    OutboundMessage,
    Position,
    PromptVersion,
    Quote,
    QuoteLine,
)
from app.review import QUESTIONS_INTRO, append_questions, question_only_draft
from app.state_machine import S, create_inquiry, transition
from evals.draft_eval import CHECKS, CHECKS_PER_DRAFT, rubric

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

db = pytest.mark.skipif(not DB, reason="no database reachable")

REVIEWER = "chef@example.com"

# the German follow-up texts exactly as every customer read them before
# the English edition — pinned byte for byte
GERMAN_TEMPLATES = {
    1: ("Sehr geehrte Damen und Herren,\n\n"
        "wir möchten kurz nachfragen, ob Sie unser Angebot vom {datum} "
        "erreicht hat und ob noch Fragen offen sind. Gerne stehen wir für "
        "Rückfragen zur Verfügung."),
    2: ("Sehr geehrte Damen und Herren,\n\n"
        "dürfen wir nachfragen, wie Sie unser Angebot vom {datum} über "
        "{summe} EUR netto beurteilen? Falls einzelne Positionen anzupassen "
        "sind, melden Sie sich gerne — wir aktualisieren das Angebot "
        "kurzfristig."),
    3: ("Sehr geehrte Damen und Herren,\n\n"
        "zu unserem Angebot vom {datum}: die angebotenen Artikel sind "
        "aktuell verfügbar. Sollte sich Ihr Bedarf zeitlich verschoben "
        "haben, geben Sie uns gerne ein kurzes Signal — wir halten die "
        "Positionen dann im Blick."),
}


# ================================================================ pure

def test_only_an_english_inquiry_reads_english():
    assert customer_language("en") == "en"
    assert customer_language(" EN ") == "en"
    for code in ("de", "other", "", None, "fr"):
        assert customer_language(code) == "de", code
    assert customer_language(SimpleNamespace(language="en")) == "en"
    assert customer_language(SimpleNamespace(language="other")) == "de"
    assert customer_language(SimpleNamespace()) == "de"     # no attribute


def test_notation_follows_the_language():
    assert fmt_money(Decimal("1701"), "en") == "1,701.00"
    assert fmt_money(Decimal("1701"), "de") == "1.701,00"
    assert fmt_money(Decimal("1701")) == "1.701,00"          # default de
    assert fmt_money(Decimal("8712.005"), "en") == "8,712.01"   # half-up
    assert fmt_money(Decimal("8712.005"), "de") == "8.712,01"
    assert fmt_qty(Decimal("2.500"), "en") == "2.5"
    assert fmt_qty(Decimal("2.500"), "de") == "2,5"
    assert fmt_qty(Decimal("7.000"), "en") == "7"
    assert fmt_pct(Decimal("12.50"), "en") == "12.5"
    assert fmt_pct(Decimal("12.00"), "de") == "12"
    assert fmt_date(date(2026, 9, 27), "en") == "27 September 2026"
    assert fmt_date(date(2026, 9, 27), "de") == "27.09.2026"
    assert fmt_date(date(2026, 1, 5), "en") == "5 January 2026"


def test_units_read_english_only_in_english():
    assert unit_label("Stk", "en") == "pcs"
    assert unit_label(None, "en") == "pcs"
    assert unit_label("Stk.", "en") == "pcs"
    assert unit_label("Paar", "en") == "pairs"
    assert unit_label("Satz", "en") == "sets"
    assert unit_label("m", "en") == "m"                # no English form
    # German output is exactly the old `unit or 'Stk'`
    assert unit_label("Stk", "de") == "Stk"
    assert unit_label(None, "de") == "Stk"
    assert unit_label("m", "de") == "m"
    assert unit_label("Paar") == "Paar"


def test_signature_per_language_never_closes_twice():
    assert SIGNATURES["de"] is SIGNATURE
    assert SIGNATURE == "\n\nMit freundlichen Grüßen\nIhr Vertriebsteam"
    assert SIGNATURES["en"] == "\n\nKind regards\nYour sales team"
    # German: unchanged behaviour, default language
    de = _with_signature("Welche Druckstufe?\n\nMit freundlichen Grüßen")
    assert de == "Welche Druckstufe?" + SIGNATURE
    assert de.count("Mit freundlichen Grüßen") == 1
    # English: the draft's own closing goes, the English signature comes
    en = _with_signature("Which pressure rating?\n\nKind regards", "en")
    assert en == "Which pressure rating?" + SIGNATURES["en"]
    assert en.count("Kind regards") == 1
    for closing in ("Best regards,", "Yours sincerely", "With kind regards"):
        out = _with_signature(f"Text.\n\n{closing}", "en")
        assert out == "Text." + SIGNATURES["en"], closing
    # a hand-written German text on an English inquiry closes ONCE, in
    # the inquiry's language — never twice in two languages
    mixed = _with_signature("Text.\n\nMit freundlichen Grüßen", "en")
    assert mixed == "Text." + SIGNATURES["en"]
    assert "Mit freundlichen" not in mixed
    assert _with_signature("Only text.", "en").endswith(SIGNATURES["en"])
    # longest first: 'kind regards' never leaves a dangling 'kind'
    assert all_closings().index("kind regards") < all_closings().index(
        "regards")
    assert all_closings().index("with kind regards") < all_closings().index(
        "kind regards")


def test_followup_templates_german_pinned_english_mirrors():
    assert CUSTOMER_TEMPLATES["de"] == GERMAN_TEMPLATES     # byte-identical
    assert list(CUSTOMER_TEMPLATES["en"]) == [1, 2, 3]
    assert customer_touch_count() == 3
    for ordinal, german in GERMAN_TEMPLATES.items():
        english = CUSTOMER_TEMPLATES["en"][ordinal]
        # the same tokens per ordinal, filled by the same facts
        assert set(re.findall(r"{\w+}", english)) == set(
            re.findall(r"{\w+}", german)), ordinal
        assert english.startswith("Dear Sir or Madam,\n\n")
        assert "quotation" in english and "Angebot" not in english
        # equivalent in length: neither a one-liner nor an essay
        de_words, en_words = len(german.split()), len(english.split())
        assert 0.6 * de_words <= en_words <= 1.4 * de_words, ordinal
    assert CUSTOMER_SUBJECTS["de"] == "Nachfrage zu unserem Angebot"
    assert customer_subject(SimpleNamespace(language="en")) == \
        "Follow-up on our quotation"
    assert customer_subject(SimpleNamespace(language="other")) == \
        "Nachfrage zu unserem Angebot"


def test_reviewer_question_texts_per_language():
    # German: exactly the text the customer always read
    assert question_only_draft(["Zeugnis 3.1?", "Farbe?"]) == (
        "Sehr geehrte Damen und Herren,\n\n"
        "vielen Dank für Ihre Anfrage. Für ein belastbares Angebot "
        "bitten wir Sie noch um kurze Rückmeldung zu folgenden "
        "Punkten:\n\n- Zeugnis 3.1?\n- Farbe?"
        "\n\nDanach erhalten Sie umgehend unser Angebot.\n\n"
        "Mit freundlichen Grüßen")
    english = question_only_draft(["Certificate 3.1?"], "en")
    assert english.startswith("Dear Sir or Madam,\n\n")
    assert "- Certificate 3.1?" in english
    assert english.endswith("Kind regards")
    assert "{" not in english and "Sehr geehrte" not in english
    # a brace in a question is text, never a template token
    assert "- {datum}?" in question_only_draft(["{datum}?"], "en")

    body = "Dear Sir or Madam,\n\nQuestion?\n\nKind regards"
    out = append_questions(body, ["Certificate 3.1?"], "en")
    assert out.endswith("Kind regards")
    assert QUESTIONS_INTRO["en"] in out
    assert out.index("Certificate") < out.index("Kind regards")
    assert QUESTIONS_INTRO["de"] not in out
    # German unchanged: intro + block before the German closing
    de = append_questions(
        "Sehr geehrte Damen und Herren,\n\nFrage?\n\nMit freundlichen Grüßen",
        ["Zeugnis 3.1?"])
    assert de.endswith("Mit freundlichen Grüßen")
    assert QUESTIONS_INTRO["de"] in de and "- Zeugnis 3.1?" in de
    assert append_questions(body, [], "en") == body


def test_question_labels_cover_every_seed_field_in_english():
    from scripts.seed import FIELD_MATRIX
    matrix = {}
    for family, field, label_de, *_ in FIELD_MATRIX:
        matrix.setdefault(family, {})[field] = {"label_de": label_de}
    for family, field, label_de, *_ in FIELD_MATRIX:
        assert field in FIELD_LABELS_EN, field
        assert question_label(matrix, family, field, "de") == label_de
        assert question_label(matrix, family, field, "en") == \
            FIELD_LABELS_EN[field]
    assert question_label(matrix, "kugelhahn", "dn", "en") == \
        "Nominal size (DN)"
    assert question_label(matrix, "kugelhahn", "product_family", "en") == \
        "Product type"
    # a field without an English label keeps its German one (a German
    # word still asks; a raw key would not)
    matrix["kugelhahn"]["farbe"] = {"label_de": "Farbe (RAL)"}
    assert question_label(matrix, "kugelhahn", "farbe", "en") == "Farbe (RAL)"
    assert UNKNOWN_FAMILY_QUESTION["de"] == \
        "Produktart (z. B. Absperrklappe, Kugelhahn)"
    assert DEFAULT_SUBJECT == {"de": "Ihre Anfrage", "en": "Your inquiry"}


def test_v2_pack_is_v1_with_the_language_rule():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    v1 = (root / "prompts/draft/kimi-k3/v1.md").read_text(encoding="utf-8")
    v2 = (root / "prompts/draft/kimi-k3/v2.md").read_text(encoding="utf-8")
    rules = re.split(r"\n\d\. ", v1.split("## Regeln (verbindlich)")[1]
                     .split("## Ausgabeformat")[0])
    # rules 1-3 (ask exactly, invent nothing, confirm neutrally) verbatim
    for rule in rules[1:4]:
        assert rule.strip() in v2, rule[:40]
    assert "Gesamtlänge unter 150 Wörter" in v2
    assert "NUR kompaktes JSON, ohne Markdown-Zäune" in v2
    for phrase in ('"language"', "Dear Sir or Madam", "Kind regards",
                   '"Re: ..."', "Sehr geehrte Damen und Herren",
                   "Mit freundlichen Grüßen", "KEINE Signatur mit"):
        assert phrase in v2, phrase
    for phrase in ('"language"', "Dear Sir or Madam", "Kind regards"):
        assert phrase not in v1, phrase


def test_settings_carry_the_english_counterparts():
    fields = Settings.model_fields
    assert fields["draft_prompt_version"].default in (1, 2)
    for name in ("quote_payment_terms_en", "quote_delivery_terms_en",
                 "company_footer_en"):
        assert fields[name].default == ""
    from app.pdf import printed_text
    assert printed_text("Zahlbar netto", "", "en") == "Zahlbar netto"
    assert printed_text("Zahlbar netto", "Payable net", "en") == "Payable net"
    assert printed_text("Zahlbar netto", "Payable net", "de") == "Zahlbar netto"
    assert printed_text("Zahlbar netto", "-", "en") == ""
    assert printed_text("-", "", "en") == ""


# ---------------------------------------------------------- the rubric

DE_CONTEXT = {
    "original_betreff": "Ihre Anfrage",
    "positionen": [{"position": 1, "familie": "kugelhahn", "menge": "6 Stk",
                    "angaben": {"werkstoff": "1.4408"}, "quelle": None}],
    "fragen": [{"position": 1, "art": "fehlend",
                "frage_nach": "Nennweite (DN)"},
               {"position": 1, "art": "fehlend",
                "frage_nach": "Druckstufe (PN)"}],
}
EN_CONTEXT = {**DE_CONTEXT, "fragen": [
    {"position": 1, "art": "fehlend", "frage_nach": "Nominal size (DN)"},
    {"position": 1, "art": "fehlend", "frage_nach": "Pressure rating (PN)"}],
    "language": "en"}
DE_BODY = ("Sehr geehrte Damen und Herren,\n\nvielen Dank für Ihre Anfrage. "
           "Für Position 1 benötigen wir noch die Nennweite (DN) und die "
           "Druckstufe (PN).\n\nDanach erhalten Sie umgehend unser "
           "Angebot.\n\nMit freundlichen Grüßen")
EN_BODY = ("Dear Sir or Madam,\n\nThank you for your inquiry. For item 1 we "
           "still need the nominal size (DN) and the pressure rating (PN)."
           "\n\nYou will then receive our quotation without delay.\n\n"
           "Kind regards")


def _checks(subject, body, context):
    return rubric(subject, body, context)["checks"]


def test_rubric_grades_each_language_by_its_own_conventions():
    assert CHECKS_PER_DRAFT == 7 and "closing" in CHECKS
    de = rubric("AW: Ihre Anfrage", DE_BODY, DE_CONTEXT)   # no key = de
    assert de["passed"] == de["total"] == 7, de
    en = rubric("Re: Your inquiry", EN_BODY, EN_CONTEXT)
    assert en["passed"] == en["total"] == 7, en
    # the language's own prefix, greeting and closing — not the other's
    assert not _checks("AW: Your inquiry", EN_BODY, EN_CONTEXT)["subject"]
    assert not _checks("Re: Ihre Anfrage", DE_BODY, DE_CONTEXT)["subject"]
    german_close = EN_BODY.replace("Kind regards", "Mit freundlichen Grüßen")
    assert not _checks("Re: x", german_close, EN_CONTEXT)["closing"]
    assert _checks("AW: x", DE_BODY + ".", DE_CONTEXT)["closing"]
    german_greet = EN_BODY.replace("Dear Sir or Madam", "Sehr geehrte Damen")
    assert not _checks("Re: x", german_greet, EN_CONTEXT)["greeting"]
    # a name after the closing is a signature: the mailer adds that
    assert not _checks("Re: x", EN_BODY + "\nJohn Doe", EN_CONTEXT)["closing"]
    # nothing is promised, in either vocabulary
    assert not _checks("Re: x", EN_BODY.replace("quotation", "price list"),
                       EN_CONTEXT)["no_prices"]
    assert not _checks("AW: x", DE_BODY.replace("Angebot", "Preisangebot"),
                       DE_CONTEXT)["no_prices"]


def test_rubric_asks_all_and_positions_per_language():
    # English: the trade designator counts ('DN' for 'Nominal size (DN)')
    body = EN_BODY.replace("the nominal size (DN)", "the DN")
    assert _checks("Re: x", body, EN_CONTEXT)["asks_all"]
    body = EN_BODY.replace("the nominal size (DN) and ", "")
    assert not _checks("Re: x", body, EN_CONTEXT)["asks_all"]
    # German: the v1 rubric's rule, unchanged — the label head must appear
    body = DE_BODY.replace("die Nennweite (DN)", "DN")
    assert not _checks("AW: x", body, DE_CONTEXT)["asks_all"]
    # positions: 'item 1' / 'line 1' in English, 'Position 1' in German
    assert _checks("Re: x", EN_BODY.replace("item 1", "line 1"),
                   EN_CONTEXT)["positions"]
    assert _checks("Re: x", EN_BODY.replace("item 1", "position no. 1"),
                   EN_CONTEXT)["positions"]
    assert not _checks("Re: x", EN_BODY.replace("item 1", "row 1"),
                       EN_CONTEXT)["positions"]
    assert not _checks("AW: x", DE_BODY.replace("Position 1", "Zeile 1"),
                       DE_CONTEXT)["positions"]
    # an unknown language code grades as German (flag-never-guess)
    assert rubric("AW: x", DE_BODY, {**DE_CONTEXT, "language": "xx"}
                  )["passed"] == 7


# ================================================================ DB

class FakeSMTP:
    sent = []

    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): pass
    def login(self, *a): pass
    def send_message(self, msg): FakeSMTP.sent.append(msg)


@pytest.fixture()
def enqueued(monkeypatch):
    calls = []
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue",
                        lambda stage, func, *a, **k: calls.append(
                            (stage, func.__name__, a)))
    monkeypatch.setattr(q, "enqueue_at", lambda *a, **k: None)
    return calls


@pytest.fixture()
def client(tmp_path, monkeypatch, enqueued):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(settings, "escalation_email", "")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []
    c = TestClient(app_module().app)
    c.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
    return c


def app_module():
    from app import main
    return main


@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def _inquiry(session, *, language, until, subject, specs=None, family=None,
             quantity=5):
    inq = create_inquiry(
        session, actor="worker:test", language=language,
        sender_email=f"c@{uuid.uuid4().hex[:8]}-lang.example")
    chain = [S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING]
    for to in chain[:chain.index(until) + 1]:
        transition(session, inq, to, actor="worker:test")
    session.add(InboundMessage(
        inquiry_id=inq.id, channel="email", sender_email=inq.sender_email,
        subject=subject, body_text="...",
        message_id_header=f"<{uuid.uuid4()}@kunde.example>",
        received_at=datetime.now(timezone.utc) - timedelta(minutes=5)))
    session.add(Position(
        inquiry_id=inq.id, line_no=1, quantity=quantity, unit="Stk",
        product_family=family or "absperrklappe", free_text="...",
        specs=specs or {"dn": 65, "pn": 16, "werkstoff": "GGG40",
                        "anschluss": "wafer"},
        confidence={"dn": 0.97}))
    session.commit()
    return inq.id


def _reviewed(session, language, subject):
    from app.workers.matching import run_matching
    from app.workers.pricing import run_pricing
    iid = _inquiry(session, language=language, until=S.MATCHING,
                   subject=subject)
    run_matching(str(iid))
    run_pricing(str(iid))
    return iid


def _pdf_text(pdf: bytes) -> str:
    import pdfplumber
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        return "\n".join(p.extract_text() or "" for p in doc.pages)


@db
def test_build_context_speaks_the_customers_language(session):
    from app.drafting import build_context
    from app.gap_check import load_matrix
    matrix = load_matrix(session)
    report = GapReport(missing=[{"line_no": 1, "field": "pn"}],
                       verify=[{"line_no": 1, "field": "dn", "value": 150}],
                       unknown_family=[2])
    en = _inquiry(session, language="en", until=S.GAP_CHECK,
                  subject="Request for quotation ball valves",
                  family="kugelhahn", quantity=3,
                  specs={"dn": 150, "werkstoff": "1.4408", "anschluss": "IG"})
    context = build_context(session, session.get(Inquiry, en), report,
                            matrix)
    assert list(context) == ["original_betreff", "positionen", "fragen",
                             "language"]              # language LAST
    assert context["language"] == "en"
    assert context["original_betreff"] == "Request for quotation ball valves"
    assert context["positionen"][0]["menge"] == "3 pcs"
    assert [q["frage_nach"] for q in context["fragen"]] == [
        "Pressure rating (PN)", "Nominal size (DN)",
        "Product type (e.g. butterfly valve, ball valve)"]
    assert context["fragen"][1] == {"position": 1, "art": "bestaetigen",
                                    "frage_nach": "Nominal size (DN)",
                                    "genannter_wert": "150"}

    de = _inquiry(session, language="de", until=S.GAP_CHECK,
                  subject="Anfrage Kugelhähne", family="kugelhahn",
                  quantity=3,
                  specs={"dn": 150, "werkstoff": "1.4408", "anschluss": "IG"})
    context = build_context(session, session.get(Inquiry, de), report,
                            matrix)
    # the qualified v1 shape plus the one new key
    assert list(context) == ["original_betreff", "positionen", "fragen",
                             "language"]
    assert context["language"] == "de"
    assert context["positionen"][0]["menge"] == "3 Stk"
    assert [q["frage_nach"] for q in context["fragen"]] == [
        "Druckstufe (PN)", "Nennweite (DN)",
        "Produktart (z. B. Absperrklappe, Kugelhahn)"]
    # 'other' is drafted in German — we have no output for it
    other = _inquiry(session, language="other", until=S.GAP_CHECK,
                     subject=None, family="kugelhahn", quantity=3,
                     specs={"dn": 150, "werkstoff": "1.4408"})
    context = build_context(session, session.get(Inquiry, other), report,
                            matrix)
    assert context["language"] == "de"
    assert context["original_betreff"] == "Ihre Anfrage"
    en_nosubject = _inquiry(session, language="en", until=S.GAP_CHECK,
                            subject=None, family="kugelhahn", quantity=3,
                            specs={"dn": 150, "werkstoff": "1.4408"})
    assert build_context(session, session.get(Inquiry, en_nosubject),
                         report, matrix)["original_betreff"] == "Your inquiry"


@db
def test_gap_and_reply_rounds_are_drafted_in_the_inquiry_language(
        session, monkeypatch):
    """The gap_check worker drafts the first round AND every round after
    a customer reply re-entered extraction (the reply-revision path):
    one code path, and it hands the model the inquiry's language."""
    import app.drafting as drafting_mod
    import app.workers.queue as q
    from app.workers.gap_check import run_gap_check
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    seen = {}

    def fake_draft(session_, context, **kw):
        seen["context"] = context
        seen["kw"] = kw
        return DraftResult(subject="Re: Request", body="Dear Sir or Madam,"
                           "\n\nWhich pressure rating (PN) do you need for "
                           "item 1?\n\nKind regards")

    monkeypatch.setattr(drafting_mod, "draft_from_context", fake_draft)
    iid = _inquiry(session, language="en", until=S.GAP_CHECK,
                   subject="Request ball valves", family="kugelhahn",
                   quantity=2,
                   specs={"dn": 15, "werkstoff": "1.4408", "anschluss": "AG"})
    run_gap_check(str(iid))
    assert seen["context"]["language"] == "en"
    assert seen["context"]["original_betreff"] == "Request ball valves"
    assert {q["frage_nach"] for q in seen["context"]["fragen"]} == {
        "Pressure rating (PN)"}
    assert seen["kw"]["inquiry_id"] == iid
    session.expire_all()
    (clarification,) = session.execute(select(Clarification).where(
        Clarification.inquiry_id == iid)).scalars().all()
    assert clarification.draft_email.startswith("Dear Sir or Madam")
    assert clarification.status == "draft"                 # human gate


@db
def test_configured_pack_is_the_default_for_every_draft(session,
                                                        monkeypatch):
    import app.drafting as drafting_mod
    from app.llm import LlmResponse
    used = []

    def fake_chat(session_, **kw):
        used.append(session_.get(PromptVersion, kw["prompt_version_id"])
                    .version)
        return LlmResponse(text='{"subject": "AW: x", "body": "y"}',
                           input_tokens=1, output_tokens=1, latency_ms=1,
                           llm_call_id=None)

    monkeypatch.setattr(drafting_mod, "chat", fake_chat)
    monkeypatch.setattr(settings, "llm_model", "kimi-k3")
    context = {**DE_CONTEXT, "language": "de"}
    for version in (1, 2):
        monkeypatch.setattr(settings, "draft_prompt_version", version)
        drafting_mod.draft_from_context(session, context)
    drafting_mod.draft_from_context(session, context, prompt_version=1)
    assert used == [1, 2, 1]
    session.rollback()


@db
def test_clarification_mail_threads_with_re_and_english_signature(
        session, monkeypatch, tmp_path):
    from app.mailer import send_clarification
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(settings, "imap_user", "vertrieb@test.invalid")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []
    iid = _inquiry(session, language="en", until=S.GAP_CHECK,
                   subject="Request for quotation", family="kugelhahn",
                   quantity=2,
                   specs={"dn": 15, "werkstoff": "1.4408", "anschluss": "AG"})
    clarification = Clarification(
        inquiry_id=iid, round_no=1, status="approved",
        missing_fields=[{"line_no": 1, "field": "pn", "kind": "missing"}],
        draft_email="Dear Sir or Madam,\n\nWhich pressure rating (PN) do "
                    "you need for item 1?\n\nKind regards")
    session.add(clarification)
    session.commit()
    outbound = send_clarification(session, clarification)
    session.commit()
    (msg,) = FakeSMTP.sent
    assert msg["Subject"] == "Re: Request for quotation"
    body = msg.get_content()
    assert body.rstrip().endswith("Kind regards\nYour sales team")
    assert body.count("Kind regards") == 1
    assert "Mit freundlichen" not in body and "AW:" not in msg["Subject"]
    assert outbound.subject == "Re: Request for quotation"
    session.expire_all()
    assert session.get(Inquiry, iid).status == "awaiting_clarification"
    # a German inquiry without a subject: the German fallback, as before
    de = _inquiry(session, language="de", until=S.GAP_CHECK, subject=None,
                  family="kugelhahn", quantity=2,
                  specs={"dn": 15, "werkstoff": "1.4408", "anschluss": "AG"})
    round_de = Clarification(
        inquiry_id=de, round_no=1, status="approved",
        missing_fields=[{"line_no": 1, "field": "pn", "kind": "missing"}],
        draft_email="Sehr geehrte Damen und Herren,\n\nWelche Druckstufe?"
                    "\n\nMit freundlichen Grüßen")
    session.add(round_de)
    session.commit()
    send_clarification(session, round_de)
    session.commit()
    assert FakeSMTP.sent[-1]["Subject"] == "Rückfrage zu Ihrer Anfrage"
    assert FakeSMTP.sent[-1].get_content().rstrip().endswith(
        "Mit freundlichen Grüßen\nIhr Vertriebsteam")
    assert FakeSMTP.sent[-1].get_content().count("Mit freundlichen") == 1


@db
def test_quote_mail_and_pdf_follow_the_customer_language(client, session,
                                                         monkeypatch):
    from app.pdf import build_quote_pdf
    from app.quoting import current_quote, fmt_money_de, quote_email_body
    en = _reviewed(session, "en", "Request butterfly valves")
    assert client.post(f"/inquiries/{en}/approve").status_code == 200
    (msg,) = FakeSMTP.sent
    assert msg["Subject"] == "Re: Request butterfly valves"
    body = msg.get_body(preferencelist=("plain",)).get_content()
    session.expire_all()
    quote = current_quote(session, en)
    (line,) = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars().all()
    assert body.startswith("Dear Sir or Madam,\n\nThank you for your inquiry.")
    assert "Item 1: 5 pcs " in body
    assert f"Total net: {fmt_money(quote.total_net, 'en')} EUR" in body
    price_label = "List price" if line.discount_pct else "Unit price"
    assert f"{price_label} {fmt_money(line.unit_price, 'en')} EUR" in body
    assert body.rstrip().endswith("Kind regards\nYour sales team")
    for german in ("Sehr geehrte", "Gesamtsumme", "Pos. 1", "Stk",
                   "Mit freundlichen"):
        assert german not in body, german
    (attachment,) = [p for p in msg.iter_attachments()]
    assert attachment.get_filename() == "Quotation_v1.pdf"
    stored = session.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == en)).scalar_one()
    assert stored.subject == "Re: Request butterfly valves"

    inquiry = session.get(Inquiry, en)
    page = _pdf_text(build_quote_pdf(session, inquiry, quote))
    for label in ("Quotation", "Item", "Qty", "Article", "Unit price",
                  "Discount", "Total net", "Quotation valid until:",
                  "Payment terms:", "Delivery terms:", "Page 1 of 1",
                  "5 pcs", "Regarding your inquiry",
                  "All prices net plus VAT and freight"):
        assert label in page, label
    assert f"{fmt_money(quote.total_net, 'en')} EUR" in page
    assert fmt_date(quote.sent_at.astimezone(
        __import__("zoneinfo").ZoneInfo("Europe/Vienna")).date(),
        "en") in page
    from app.quoting import quote_number
    for german in (f"Angebot {quote_number(inquiry)}", "Angebot gültig",
                   "Gesamt netto", "Seite 1 von 1", "Menge", "Einzelpreis",
                   "Zahlungsbedingungen"):
        assert german not in page, german
    # the German terms and footer are printed until English counterparts
    # exist (never a blank the customer reads as 'no terms') ...
    assert settings.quote_payment_terms in page
    assert settings.company_footer in page
    # ... then the English ones; '-' omits the line
    monkeypatch.setattr(settings, "quote_payment_terms_en",
                        "Payable within 30 days net.")
    monkeypatch.setattr(settings, "quote_delivery_terms_en", "-")
    monkeypatch.setattr(settings, "company_footer_en",
                        "Our general terms of sale apply.")
    page = _pdf_text(build_quote_pdf(session, inquiry, quote))
    assert "Payment terms: Payable within 30 days net." in page
    assert "Delivery terms:" not in page
    assert "Our general terms of sale apply." in page
    assert settings.company_footer not in page

    # the German document and mail: exactly what they were
    de = _reviewed(session, "de", "Anfrage Klappen")
    FakeSMTP.sent = []
    assert client.post(f"/inquiries/{de}/approve").status_code == 200
    (msg,) = FakeSMTP.sent
    assert msg["Subject"] == "AW: Anfrage Klappen"
    body = msg.get_body(preferencelist=("plain",)).get_content()
    session.expire_all()
    quote_de = current_quote(session, de)
    assert body.startswith("Sehr geehrte Damen und Herren,\n\n"
                           "vielen Dank für Ihre Anfrage. Gerne bieten wir "
                           "Ihnen an:\n\nPos. 1: 5 Stk ")
    assert f"Gesamtsumme netto: {fmt_money_de(quote_de.total_net)} EUR" in body
    assert body.rstrip().endswith("Mit freundlichen Grüßen\nIhr Vertriebsteam")
    assert [p.get_filename() for p in msg.iter_attachments()] == [
        "Angebot_v1.pdf"]
    assert quote_email_body(session, session.get(Inquiry, de), quote_de) == \
        body[:body.index("\n\nMit freundlichen Grüßen")]
    page = _pdf_text(build_quote_pdf(session, session.get(Inquiry, de),
                                     quote_de))
    for label in ("Angebot", "Pos.", "Menge", "Artikel", "Einzelpreis",
                  "Rabatt", "Gesamt netto", "Angebot gültig bis:",
                  "Zahlungsbedingungen:", "Lieferbedingungen:",
                  "Seite 1 von 1", "5 Stk", "Zu Ihrer Anfrage",
                  "Alle Preise netto zzgl. MwSt. und Fracht."):
        assert label in page, label
    assert "Quotation" not in page and "pcs" not in page


@db
def test_english_followups_render_english_internal_stays_german(
        client, session):
    from app.workers.followup import draft_followup_job, send_followup_job
    en = _reviewed(session, "en", "Request butterfly valves")
    assert client.post(f"/inquiries/{en}/approve").status_code == 200
    session.expire_all()
    quote = session.execute(select(Quote).where(
        Quote.inquiry_id == en)).scalar_one()
    touches = session.execute(select(FollowUp).where(
        FollowUp.quote_id == quote.id).order_by(FollowUp.touch_no)
    ).scalars().all()
    reminder = next(t for t in touches if t.kind == "reminder")
    first, second = [t for t in touches if t.kind == "customer"][:2]
    for touch in (reminder, first, second):
        draft_followup_job(str(touch.id))
    session.expire_all()
    sent_day = fmt_date(quote.sent_at.astimezone(
        __import__("zoneinfo").ZoneInfo("Europe/Vienna")).date(), "en")
    draft_one = session.get(FollowUp, first.id).draft_email
    assert draft_one == CUSTOMER_TEMPLATES["en"][1].format(datum=sent_day)
    draft_two = session.get(FollowUp, second.id).draft_email
    assert draft_two == CUSTOMER_TEMPLATES["en"][2].format(
        datum=sent_day, summe=fmt_money(quote.total_net, "en"))
    assert "EUR net" in draft_two and "netto" not in draft_two
    # the D3 reminder is a staff notice: German, whatever the customer wrote
    internal = session.get(FollowUp, reminder.id)
    assert internal.draft_email.startswith("Interne Erinnerung")
    assert "EUR netto" in internal.draft_email

    FakeSMTP.sent = []
    assert client.post(f"/followups/{first.id}/approve").status_code == 200
    send_followup_job(str(first.id))
    (msg,) = FakeSMTP.sent
    assert msg["Subject"] == "Follow-up on our quotation"
    body = msg.get_content()
    assert body.startswith("Dear Sir or Madam,")
    assert body.rstrip().endswith("Kind regards\nYour sales team")
    assert "Mit freundlichen" not in body

    # a German quote's follow-up: the German subject and text as before
    de = _reviewed(session, "de", "Anfrage Klappen")
    assert client.post(f"/inquiries/{de}/approve").status_code == 200
    session.expire_all()
    quote_de = session.execute(select(Quote).where(
        Quote.inquiry_id == de)).scalar_one()
    first_de = session.execute(select(FollowUp).where(
        FollowUp.quote_id == quote_de.id, FollowUp.kind == "customer")
        .order_by(FollowUp.touch_no)).scalars().first()
    draft_followup_job(str(first_de.id))
    session.expire_all()
    assert session.get(FollowUp, first_de.id).draft_email == \
        GERMAN_TEMPLATES[1].format(datum=quote_de.sent_at.astimezone(
            __import__("zoneinfo").ZoneInfo("Europe/Vienna")
        ).strftime("%d.%m.%Y"))
    FakeSMTP.sent = []
    assert client.post(f"/followups/{first_de.id}/approve"
                       ).status_code == 200
    send_followup_job(str(first_de.id))
    assert FakeSMTP.sent[-1]["Subject"] == "Nachfrage zu unserem Angebot"


@db
def test_reviewer_rounds_for_an_english_inquiry(client, session,
                                                 monkeypatch):
    import app.workers.review_drafting as job_mod
    # free-text only: the template, no model, in English
    en = _reviewed(session, "en", "Request butterfly valves")
    r = client.post(f"/inquiries/{en}/request-clarification",
                    json={"questions": ["Is delivery in week 40 possible?"]})
    assert r.status_code == 200 and r.json()["drafting"] is False
    session.expire_all()
    draft = session.get(Clarification, uuid.UUID(r.json()["id"])).draft_email
    assert draft.startswith("Dear Sir or Madam,\n\n")
    assert "- Is delivery in week 40 possible?" in draft
    assert draft.rstrip().endswith("Kind regards")
    assert "Sehr geehrte" not in draft

    # fields + free text: the model drafts the fields (in the inquiry's
    # language, through build_context), the questions are appended in
    # English before the English closing
    en2 = _reviewed(session, "en", "Request butterfly valves")
    r = client.post(f"/inquiries/{en2}/request-clarification", json={
        "fields": [{"line_no": 1, "field": "medium"}],
        "questions": ["Is a 3.1 certificate required?"]})
    assert r.status_code == 200 and r.json()["drafting"] is True
    seen = {}

    def fake_draft(session_, inquiry, report, matrix, **kw):
        from app.drafting import build_context
        seen["context"] = build_context(session_, inquiry, report, matrix)
        return DraftResult(subject="Re: Request butterfly valves",
                           body="Dear Sir or Madam,\n\nWhich medium is the "
                                "valve in item 1 used for?\n\nKind regards")

    monkeypatch.setattr(job_mod, "draft_clarification", fake_draft)
    job_mod.draft_reviewer_clarification_job(r.json()["id"])
    assert seen["context"]["language"] == "en"
    assert [q["frage_nach"] for q in seen["context"]["fragen"]] == ["Medium"]
    session.expire_all()
    draft = session.get(Clarification, uuid.UUID(r.json()["id"])).draft_email
    assert QUESTIONS_INTRO["en"] in draft
    assert "- Is a 3.1 certificate required?" in draft
    assert draft.index("certificate") < draft.index("Kind regards")
    assert draft.rstrip().endswith("Kind regards")
    assert QUESTIONS_INTRO["de"] not in draft


@db
def test_draft_eval_runs_every_gap_case_in_both_languages(session,
                                                          monkeypatch):
    """The eval contexts come from the same label machinery as the
    worker's, in both languages over the same truth; a 429 is waited out
    (ten minutes, bounded), never scored."""
    import pathlib

    import app.drafting as drafting_mod
    import evals.run as run_mod
    from app.gap_check import load_matrix
    from app.llm import LlmCallFailed

    root = pathlib.Path(__file__).resolve().parent.parent
    cases = []
    for name in ("email_clean_single", "email_gap_dn_pn",
                 "email_gap_werkstoff", "email_sanity_trap_dn500"):
        truth = json.loads((root / "evals/golden_cases" / name / "case.json")
                           .read_text(encoding="utf-8"))["ground_truth"]
        cases.append(SimpleNamespace(name=name, ground_truth=truth))
    matrix = load_matrix(session)
    de = run_mod._draft_context_from_truth(cases[1].ground_truth, matrix)
    en = run_mod._draft_context_from_truth(cases[1].ground_truth, matrix,
                                           "en")
    assert de["language"] == "de" and en["language"] == "en"
    assert de["original_betreff"] == "Ihre Anfrage"
    assert en["original_betreff"] == "Your inquiry"
    assert de["positionen"][0]["menge"] == "6 Stk"
    assert en["positionen"][0]["menge"] == "6 pcs"
    assert [q["frage_nach"] for q in de["fragen"]] == ["Nennweite (DN)",
                                                        "Druckstufe (PN)"]
    assert [q["frage_nach"] for q in en["fragen"]] == [
        "Nominal size (DN)", "Pressure rating (PN)"]
    trap = run_mod._draft_context_from_truth(cases[3].ground_truth, matrix,
                                             "en")
    assert trap["fragen"][0]["art"] == "bestaetigen"
    assert trap["fragen"][0]["frage_nach"] == "Nominal size (DN)"

    calls, sleeps = [], []

    def fake_draft(session_, context, **kw):
        calls.append((context["language"], kw["prompt_version"]))
        if len(calls) == 1:
            raise LlmCallFailed("HTTPStatusError: Client error '429 Too "
                                "Many Requests'")
        if context["language"] == "de":
            return DraftResult(subject="AW: Ihre Anfrage", body=(
                "Sehr geehrte Damen und Herren,\n\n" + " ".join(
                    f"Bitte nennen Sie für Position {q['position']} "
                    f"{q['frage_nach']}." for q in context["fragen"])
                + "\n\nMit freundlichen Grüßen"))
        return DraftResult(subject="Re: Your inquiry", body=(
            "Dear Sir or Madam,\n\n" + " ".join(
                f"Please confirm the {q['frage_nach']} for item "
                f"{q['position']}." for q in context["fragen"])
            + "\n\nKind regards"))

    monkeypatch.setattr(drafting_mod, "draft_from_context", fake_draft)
    results = run_mod.live_draft_predictions(session, cases, "kimi-k3", 2,
                                             sleep=sleeps.append)
    # 3 cases with something to ask x 2 languages; the clean case skipped
    assert sorted(results) == sorted(
        f"{n}[{lang}]" for n in ("email_gap_dn_pn", "email_gap_werkstoff",
                                 "email_sanity_trap_dn500")
        for lang in ("de", "en"))
    assert all(r["passed"] == r["total"] == CHECKS_PER_DRAFT
               for r in results.values()), results
    assert all(r["draft"]["body"] for r in results.values())
    assert sleeps == [run_mod.DRAFT_THROTTLE_BACKOFF_S]
    assert run_mod.DRAFT_THROTTLE_BACKOFF_S >= 600
    assert len(calls) == 7                     # one 429 re-asked
    assert {v for _, v in calls} == {2}
    from evals.draft_eval import aggregate_drafts
    scores = aggregate_drafts(results)
    assert scores == {"cases": 6, "checks_passed": 42, "checks_total": 42,
                      "overall": 1.0}


def test_temperature_ranges_read_in_the_drafts_language():
    """English customer drafts say 'to' with a decimal point; the
    reviewer side keeps the German form edit_spec parses back."""
    from app.normalization import format_temperatur
    assert format_temperatur([-10, 90]) == "-10 bis 90 \u00b0C"
    assert format_temperatur([-10, 90], "en") == "-10 to 90 \u00b0C"
    assert format_temperatur([None, 7.5]) == "max. 7,5 \u00b0C"
    assert format_temperatur([None, 7.5], "en") == "max. 7.5 \u00b0C"
    assert format_temperatur([20, 20], "en") == "20 \u00b0C"


@db
def test_staff_pdf_download_is_named_in_the_customers_language(
        client, session):
    for language, name in (("en", "Quotation_v1.pdf"),
                           ("de", "Angebot_v1.pdf")):
        iid = _reviewed(session, language, f"Anfrage {language}")
        r = client.get(f"/inquiries/{iid}/quote.pdf")
        assert r.status_code == 200, r.text
        assert f'filename="{name}"' in r.headers["content-disposition"]


@db
def test_english_draft_context_renders_temperature_in_english(session):
    from app.drafting import build_context
    from app.gap_check import load_matrix
    matrix = load_matrix(session)
    report = GapReport(missing=[{"line_no": 1, "field": "anschluss"}],
                       verify=[], unknown_family=[])
    specs = {"dn": 65, "pn": 16, "werkstoff": "GGG40",
             "temperatur": [-10, 90]}
    for language, expected_text in (("en", "-10 to 90 °C"),
                                    ("de", "-10 bis 90 °C")):
        iid = _inquiry(session, language=language, until=S.GAP_CHECK,
                       subject="x", specs=specs)
        context = build_context(session, session.get(Inquiry, iid), report,
                                matrix)
        assert context["positionen"][0]["angaben"]["temperatur"] == expected_text

"""M1 capture completeness at the ingestion core: attachment bytes
survive untouched, late reply attachments in the new formats, internal
forwards (sender = the ORIGINAL sender, every reply target follows),
customer matching (exact contact > company domain, never freemail,
never an ambiguous domain), freemail-scoped duplicate suspicion, and the
language column. DB-backed; auto-skips without a database."""

import uuid
from email.message import EmailMessage

import pytest
from sqlalchemy import select, text

import app.mailer as mailer_mod
from app.config import settings
from app.intake import (
    FLAG_FORWARD_NO_ORIGIN,
    FLAG_INTERNAL_SENDER,
    ingest_eml,
    match_customer,
    parse_eml,
    resolve_forward,
)
from app.models import (
    Customer,
    CustomerContact,
    CustomerDomain,
    InboundMessage,
    Inquiry,
    InquiryEvent,
)

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

INTERNAL = "grosshandel-intern.example"


class FakeSMTP:
    sent = []

    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): pass
    def login(self, *a): pass
    def send_message(self, msg): FakeSMTP.sent.append(msg)


@pytest.fixture()
def session(tmp_path, monkeypatch):
    if not DB:
        pytest.skip("no database reachable")
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "internal_domains", INTERNAL)
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def uniq(prefix="k"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def mail(body, sender, subject="Anfrage", attachments=(), in_reply_to=None):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "anfragen@supplier.example"
    msg["Subject"] = subject
    msg["Message-ID"] = f"<{uuid.uuid4()}@test.example>"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    msg.set_content(body)
    for name, maintype, subtype, payload in attachments:
        msg.add_attachment(payload, maintype=maintype, subtype=subtype,
                           filename=name)
    return msg


def genesis(session, inquiry_id):
    return session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == inquiry_id,
        InquiryEvent.from_state.is_(None))).scalars().one().detail


def customer_with_domain(session, domain=None, legacy=False):
    domain = domain or f"{uniq('firma')}.example"
    customer = Customer(name=f"Kunde {domain}",
                        erp_customer_no=uniq("K"),
                        default_email_domain=domain if legacy else None)
    session.add(customer)
    session.flush()
    if not legacy:
        session.add(CustomerDomain(customer_id=customer.id, domain=domain))
    session.commit()
    return customer, domain


# ------------------------------------------------------- attachment bytes

def test_text_attachment_without_charset_keeps_its_bytes(session):
    """get_content() decoded text/* parts as ASCII when no charset was
    declared: a cp1252 CSV lost every umlaut before the parser (which
    sniffs the encoding itself) ever saw it."""
    raw_csv = "Menge;Artikel\n20;Kugelhähne DN25\n".encode("cp1252")
    msg = mail("siehe Anhang", f"e@{uniq()}.example",
               attachments=[("liste.csv", "text", "csv", raw_csv)])
    (name, mime, payload), = parse_eml(msg.as_bytes()).attachments
    assert payload == raw_csv

    result = ingest_eml(session, msg.as_bytes())
    session.commit()
    from app.workers.parsing import _parse_and_store
    message = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == result.inquiry_id)).scalars().one()
    (entry,) = _parse_and_store(message)
    assert entry["parse_status"] == "parsed" and entry["parser"] == "csv"
    from app import rawstore
    assert "Kugelhähne DN25" in rawstore.resolve(
        entry["parsed_uri"]).read_text(encoding="utf-8")


def test_unsupported_doc_is_stated_to_extraction(session):
    """.doc stays unsupported, but it carries customer content: the
    extraction text names it 'Anhang NICHT lesbar', never drops it."""
    from app.workers.extraction import _message_part
    from app.workers.parsing import _parse_and_store

    msg = mail("Liste im Anhang", f"e@{uniq()}.example",
               attachments=[("liste.doc", "application", "msword",
                             b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest"),
                            ("smime.p7s", "application",
                             "pkcs7-signature", b"sig")])
    result = ingest_eml(session, msg.as_bytes())
    session.commit()
    message = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == result.inquiry_id)).scalars().one()
    message.attachments = _parse_and_store(message)
    doc, sig = message.attachments
    assert doc["parse_status"] == "unsupported" and doc["parse_error"]
    assert sig["parse_status"] == "unsupported" and "parse_error" not in sig
    part = _message_part(message, first=True)
    assert "Anhang NICHT lesbar: liste.doc" in part
    assert "smime.p7s" not in part            # junk stays quiet


def test_late_reply_attachments_in_new_formats_are_parsed(session):
    """Replies re-enter at EXTRACTING and skip the parsing stage; the
    late path must read the new formats too (docx + csv)."""
    import io
    import zipfile

    from app.state_machine import S, transition
    from app.workers.extraction import (
        _assemble_conversation,
        _parse_late_attachments,
    )

    sender = f"e@{uniq()}.example"
    first = mail("Anfrage Klappen, Mengen folgen", sender)
    created = ingest_eml(session, first.as_bytes())
    session.commit()
    inquiry = session.get(Inquiry, created.inquiry_id)
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK,
               S.AWAITING_CLARIFICATION):
        transition(session, inquiry, to, actor="worker:t")
    session.commit()

    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", (
            f'<w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>'
            f'12 Stk Absperrklappe DN80 PN16</w:t></w:r></w:p>'
            f'</w:body></w:document>'))
    reply = mail("Mengen anbei", sender, subject="AW: Anfrage",
                 in_reply_to=first["Message-ID"],
                 attachments=[
                     ("mengen.docx", "application",
                      "vnd.openxmlformats-officedocument"
                      ".wordprocessingml.document", buffer.getvalue()),
                     ("werkstoff.csv", "text", "csv",
                      "Pos;Werkstoff\n1;GGG40\n".encode("cp1252"))])
    result = ingest_eml(session, reply.as_bytes())
    session.commit()
    assert result.resumed

    assert _parse_late_attachments(session, inquiry) == 2
    conversation = _assemble_conversation(session, inquiry)
    assert "12 Stk Absperrklappe DN80 PN16" in conversation
    assert "GGG40" in conversation


# ------------------------------------------------------ internal forwards

FORWARD_VARIANTS = {
    "outlook_de": ("Bitte anbieten, danke.\n\n"
                   "Von: Pichler, Hans <{orig}>\n"
                   "Gesendet: Montag, 21. September 2026 09:14\n"
                   "An: verkauf@{internal}\nBetreff: Anfrage Klappen\n\n"
                   "20 Stk Absperrklappe DN50 PN16"),
    "outlook_en_mailto": ("FYI\n\n-----Original Message-----\n"
                          "From: Hans Pichler [mailto:{orig}]\n"
                          "Sent: Monday, September 21, 2026 9:14 AM\n"
                          "Subject: RFQ\n\n20 pcs butterfly valve DN50"),
    "gmail_en": ("---------- Forwarded message ---------\n"
                 "From: Hans Pichler <{orig}>\n"
                 "Date: Mon, 21 Sep 2026 at 09:14\n"
                 "Subject: Anfrage\n\n20 Stk Klappe DN50"),
    "gmail_de": ("---------- Weitergeleitete Nachricht ---------\n"
                 "Von: Hans Pichler <{orig}>\nDate: Mo., 21. Sept. 2026\n"
                 "Subject: Anfrage\n\n20 Stk Klappe DN50"),
    "apple_de": ("Anfang der weitergeleiteten Nachricht:\n\n"
                 "Von: Hans Pichler <{orig}>\nBetreff: Anfrage\n"
                 "Datum: 21. September 2026\n\n20 Stk Klappe DN50"),
    "thunderbird_tab": ("-------- Weitergeleitete Nachricht --------\n"
                        "Betreff: \tAnfrage\nDatum: \tMon, 21 Sep 2026\n"
                        "Von: \tHans Pichler <{orig}>\n\n20 Stk Klappe"),
    "rich_text_stars": ("*From:* Hans Pichler <{orig}>\n*Sent:* Monday\n"
                        "\n20 pcs valve"),
    "quoted": ("> Von: Hans Pichler <{orig}>\n> Betreff: Anfrage\n>\n"
               "> 20 Stk Klappe"),
}


@pytest.mark.parametrize("variant", sorted(FORWARD_VARIANTS))
def test_internal_forward_binds_the_original_sender(session, variant):
    customer, domain = customer_with_domain(session)
    original = f"h.pichler@{domain}"
    forwarder = f"max.muster@{INTERNAL}"
    body = FORWARD_VARIANTS[variant].format(orig=original, internal=INTERNAL)
    result = ingest_eml(session, mail(body, f"Max <{forwarder}>",
                                      subject="WG: Anfrage").as_bytes())
    session.commit()

    inquiry = session.get(Inquiry, result.inquiry_id)
    assert inquiry.sender_email == original
    assert inquiry.customer_id == customer.id
    detail = genesis(session, inquiry.id)
    assert detail["forwarded_by"] == forwarder
    assert detail["forward_origin_source"] == "text"
    assert detail["customer_match"] == "domain"
    # the inbound row keeps the TRUE envelope sender
    message = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == inquiry.id)).scalars().one()
    assert message.sender_email == forwarder


def test_colleague_chain_resolves_to_the_customer(session):
    _, domain = customer_with_domain(session)
    body = ("kannst du das anbieten?\n\n"
            f"Von: Kollegin <anna@{INTERNAL}>\nBetreff: WG: Anfrage\n\n"
            "bitte weiterleiten\n\n"
            f"Von: Hans <h@{domain}>\nBetreff: Anfrage\n\n5 Klappen DN80")
    result = ingest_eml(session, mail(body, f"max@verkauf.{INTERNAL}")
                        .as_bytes())        # subdomain counts as internal
    session.commit()
    assert session.get(Inquiry, result.inquiry_id).sender_email == \
        f"h@{domain}"


def test_forward_as_attachment_finds_the_original(session):
    _, domain = customer_with_domain(session)
    inner = EmailMessage()
    inner["From"] = f"Hans <h@{domain}>"
    inner["Subject"] = "Anfrage"
    inner.set_content("12 Stk Kugelhahn DN25 PN40")
    outer = mail("siehe Anlage", f"max@{INTERNAL}", subject="WG: Anfrage")
    outer.add_attachment(inner)
    result = ingest_eml(session, outer.as_bytes())
    session.commit()
    assert session.get(Inquiry, result.inquiry_id).sender_email == \
        f"h@{domain}"
    assert genesis(session, result.inquiry_id)["forward_origin_source"] \
        == "anhang"


def test_forward_without_original_keeps_forwarder_and_flags(session):
    forwarder = f"max@{INTERNAL}"
    body = ("bitte anbieten\n\n-----Original Message-----\n"
            "Von: Pichler Hans\nGesendet: Montag\n\n20 Klappen DN50")
    result = ingest_eml(session, mail(body, forwarder,
                                      subject="WG: Anfrage").as_bytes())
    session.commit()
    inquiry = session.get(Inquiry, result.inquiry_id)
    assert inquiry.sender_email == forwarder and inquiry.customer_id is None
    detail = genesis(session, inquiry.id)
    assert detail["internal_sender"] == forwarder
    assert FLAG_FORWARD_NO_ORIGIN in detail["flags"]


def test_internal_non_forward_is_flagged_differently(session):
    result = ingest_eml(session, mail(
        "Kunde Meier hat angerufen: 3 Kugelhähne DN20",
        f"innendienst@{INTERNAL}", subject="Telefonat").as_bytes())
    session.commit()
    assert FLAG_INTERNAL_SENDER in genesis(session, result.inquiry_id)[
        "flags"]


def test_no_internal_domains_configured_means_no_rewrite(session,
                                                         monkeypatch):
    monkeypatch.setattr(settings, "internal_domains", "")
    body = "Von: Hans <h@kunde.example>\n\n20 Klappen"
    result = ingest_eml(session, mail(body, f"max@{INTERNAL}").as_bytes())
    session.commit()
    assert session.get(Inquiry, result.inquiry_id).sender_email == \
        f"max@{INTERNAL}"


def test_replies_to_a_forwarded_inquiry_go_to_the_original(session,
                                                           monkeypatch):
    """Outbound recipients come from inquiry.sender_email — for an
    internal forward that is the ORIGINAL sender, for the clarification
    and for the quote mail alike."""
    from app.mailer import send_clarification, send_quote_email
    from app.models import Clarification
    from app.state_machine import S, transition

    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(settings, "imap_user", "intake@supplier.example")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []
    _, domain = customer_with_domain(session)
    body = f"bitte anbieten\n\nVon: Hans <h@{domain}>\n\n20 Klappen DN50"
    result = ingest_eml(session, mail(body, f"max@{INTERNAL}").as_bytes())
    inquiry = session.get(Inquiry, result.inquiry_id)
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
        transition(session, inquiry, to, actor="worker:t")
    clarification = Clarification(inquiry_id=inquiry.id, round_no=1,
                                  missing_fields=[], status="approved",
                                  draft_email="Welche Druckstufe?")
    session.add(clarification)
    session.flush()
    send_clarification(session, clarification)
    send_quote_email(session, inquiry, "Ihr Angebot", "Anbei.")
    assert [m["To"] for m in FakeSMTP.sent] == [f"h@{domain}"] * 2


def test_forward_origin_scan_is_linear_on_hostile_lines():
    """The unbounded '.*?([\\w.+-]+@...' backtracked quadratically on a
    long '@'-less 'From:' line — a crafted mail to the public intake
    address could pin the worker. Every repetition is bounded now."""
    import time

    from app.intake import forward_origins

    hostile = "\n".join(["From: " + "a" * 60000] * 3
                        + ["Von: " + "a." * 30000])
    started = time.monotonic()
    assert forward_origins(hostile, None) == []
    assert time.monotonic() - started < 2.0
    # still reads the real shapes, incl. a 64-char local part
    local = "x" * 64
    assert forward_origins(f"From: <{local}@kunde.example>", None) == \
        [f"{local}@kunde.example"]


def test_resolve_forward_ignores_internal_and_invalid_candidates(
        monkeypatch):
    monkeypatch.setattr(settings, "internal_domains", INTERNAL)
    parsed = parse_eml(mail(
        f"Von: a@{INTERNAL}\n\nVon: x@capture.invalid\n\nVon: c@kunde.at",
        f"max@{INTERNAL}").as_bytes())
    assert resolve_forward(parsed) == ("c@kunde.at", "text", True)


# ----------------------------------------------------- customer matching

def test_freemail_never_domain_matches_even_with_legacy_data(session):
    """Legacy default_email_domain='gmx.at' (a sloppy import) must not
    turn every gmx.at sender into that customer."""
    customer = Customer(name="Legacy gmx", default_email_domain="gmx.at")
    session.add(customer)
    session.flush()
    assert match_customer(session, f"{uniq()}@gmx.at").customer is None
    session.rollback()


def test_exact_contact_beats_everything_incl_freemail(session):
    customer, _ = customer_with_domain(session)
    address = f"{uniq('office')}@gmx.at"
    session.add(CustomerContact(customer_id=customer.id, email=address,
                                name="Büro"))
    session.commit()
    result = ingest_eml(session, mail("20 Klappen DN50",
                                      address.upper()).as_bytes())
    session.commit()
    inquiry = session.get(Inquiry, result.inquiry_id)
    assert inquiry.customer_id == customer.id
    assert genesis(session, inquiry.id)["customer_match"] == "kontakt"


def test_second_company_domain_matches(session):
    customer, _ = customer_with_domain(session)
    extra = f"{uniq('zweit')}.example"
    session.add(CustomerDomain(customer_id=customer.id, domain=extra))
    session.commit()
    match = match_customer(session, f"einkauf@{extra.upper()}")
    assert match.customer.id == customer.id and match.basis == "domain"


def test_ambiguous_domain_is_flagged_never_picked(session):
    domain = f"{uniq('doppelt')}.example"
    first, _ = customer_with_domain(session, domain)
    second = Customer(name="Zweitkunde", erp_customer_no=uniq("K"),
                      default_email_domain=domain)
    session.add(second)
    session.commit()
    result = ingest_eml(session, mail("20 Klappen",
                                      f"einkauf@{domain}").as_bytes())
    session.commit()
    inquiry = session.get(Inquiry, result.inquiry_id)
    assert inquiry.customer_id is None
    assert any("2 Kunden zugeordnet" in f
               for f in genesis(session, inquiry.id)["flags"])


def test_internal_address_never_matches_a_contact(session):
    customer, _ = customer_with_domain(session)
    address = f"aussendienst@{INTERNAL}"
    session.add(CustomerContact(customer_id=customer.id, email=address))
    session.flush()
    assert match_customer(session, address).customer is None
    session.rollback()


def test_contact_email_must_be_stored_lowercase(session):
    from sqlalchemy.exc import IntegrityError
    customer, _ = customer_with_domain(session)
    session.add(CustomerContact(customer_id=customer.id,
                                email="Gross@Firma.example"))
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


# ------------------------------------------- duplicate suspicion scoping

def test_two_freemail_strangers_are_not_duplicate_suspects(session):
    """Suspicion was scoped to the sender DOMAIN: two unrelated gmx.at
    customers both writing 'Anfrage Klappen' within a week were flagged
    as duplicates of each other."""
    subject = f"Anfrage Klappen {uniq()}"
    ingest_eml(session, mail("20 Stk DN50 bitte", f"{uniq()}@gmx.at",
                             subject=subject).as_bytes())
    session.commit()
    second = ingest_eml(session, mail("8 Stk DN80 bitte", f"{uniq()}@gmx.at",
                                      subject=subject).as_bytes())
    session.commit()
    assert second.suspects == []

    # the SAME freemail address still is a suspect
    address = f"{uniq()}@gmx.at"
    ingest_eml(session, mail("20 Stk DN50 bitte", address,
                             subject=subject + "x").as_bytes())
    session.commit()
    third = ingest_eml(session, mail("20 Stk DN50 bitte", address,
                                     subject=subject + "x").as_bytes())
    session.commit()
    assert third.suspects and "subject_match" in third.suspects[0]["signals"]


def test_forward_is_compared_with_the_customers_direct_mail(session):
    """Customer mails us AND the salesperson forwards the same mail: the
    forward's envelope sender is internal, but it is compared as the
    customer's (effective sender) and flagged."""
    _, domain = customer_with_domain(session)
    subject = f"Anfrage BV {uniq()}"
    direct = ingest_eml(session, mail("8 Stk Klappe DN80 PN16",
                                      f"h@{domain}",
                                      subject=subject).as_bytes())
    session.commit()
    body = f"bitte anbieten\n\nVon: Hans <h@{domain}>\n\n8 Stk Klappe DN80"
    forward = ingest_eml(session, mail(body, f"max@{INTERNAL}",
                                       subject=f"WG: {subject}").as_bytes())
    session.commit()
    assert [s["inquiry_id"] for s in forward.suspects] == \
        [str(direct.inquiry_id)]


# --------------------------------------------------------------- language

def test_language_column_and_flag_at_intake(session):
    result = ingest_eml(session, mail(
        "Dear Sir or Madam, please send us your best offer for the "
        "following: 20 pcs butterfly valve DN50 PN16. Thank you and best "
        "regards", f"buyer@{uniq()}.example", subject="RFQ").as_bytes())
    session.commit()
    inquiry = session.get(Inquiry, result.inquiry_id)
    assert inquiry.language == "en"
    detail = genesis(session, inquiry.id)
    assert detail["language"] == {"code": "en", "sure": True}
    assert "Anfrage auf Englisch — Kundenausgabe auf Englisch" in detail["flags"]

    short = ingest_eml(session, mail("20x DN50", f"b@{uniq()}.example")
                       .as_bytes())
    session.commit()
    assert session.get(Inquiry, short.inquiry_id).language == "de"
    assert genesis(session, short.inquiry_id)["language"] == \
        {"code": "de", "sure": False}

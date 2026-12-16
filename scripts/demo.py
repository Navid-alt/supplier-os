"""Demo box: reset, load and run the scripted demo data set (demo/).

    python -m scripts.demo reset  [--force]   # wipe inquiry side, base data, history
    python -m scripts.demo load   [--force]   # ingest the 12 inquiries (no processing)
    python -m scripts.demo run    [--force] [--only 01,02]
    python -m scripts.demo status [--json]
    python -m scripts.demo outbox
    python -m scripts.demo tender [--force]   # DEMO profile, DEMO evidence, story procedures
    python -m scripts.demo reply  [--approve] # the customer answers the clarification of #12
    python -m scripts.demo [--lang de|en] <command> [--lang de|en]   # edition, default de

Two editions of the same storyline (demo/README.md): the German set in
demo/ and, since 2026-09-27, the English set in demo/en/ — same
customers, numbers and prices, English mails and attachments, English
catalogue names (scripts.seed CATALOG_TEXTS) and English rule names.
`--lang` (or DEMO_LANG in the environment) picks the edition for every
command; the loaded edition is recorded by the reset in the data itself
(the seed catalogue's names, scripts.seed.catalog_language), and run/
load/reply refuse when it differs from the one selected — a German mail
set against English catalogue names would put mixed-language quotes in
the outbox. `status` reports both. The recordings directory is shared
(hash-keyed by the exact request text; the English texts add their own
files once recorded).

Everything runs through the REAL code paths, synchronously in this
process: intake (ingest_eml), the stage job functions the RQ worker
runs (parse, extract, gap check, match, price, classify, follow-up
touch), the API's own approval/outcome handlers, the price-rule and
customer importers. The only difference to the live worker is the
transport: jobs a stage enqueues are executed here, one after the
other, each in its own transaction (InlineQueue). Scheduled jobs
(follow-up days, clarification expiry) are recorded, never handed to
Redis — a demo reset would leave them pointing at deleted rows.

The LLM provider comes from the environment: LLM_PROVIDER=recorded +
LLM_RECORDINGS_DIR=demo/recordings replays the committed recordings
(the demo default, zero live calls), a live provider (+ LLM_RECORD_TO)
records new ones. Timestamps are today's: a backdated history would
need hand-written events, which the state machine forbids — the history
quotes are therefore sent minutes before the storyline, not months.

Guards (docs/DEMO.md): no command writes unless the mail sink is active
(no real mail may ever leave during a demo) — no override. reset/load/
run/tender refuse without --force when the database looks like
production: its name contains prod/live/kunde/customer/pilot, BASE_URL
is https://, SHADOW_MODE is on, it holds inquiries whose senders are not
synthetic (example.*, *.example, *.test, *.invalid), or an active
catalog other than the demo catalog would be matched against.
"""

import argparse
import json
import os
import re
import sys
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from datetime import time as dtime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal

# the demo-vs-real rules are shared with the LLM recorder (app.llm)
from app.demobox import (  # noqa: F401  (part of this CLI's surface)
    PRODUCTION_NAME_RE,
    SYNTHETIC_DOMAINS,
    database_name,
    environment_reasons,
    synthetic_address,
)
from app.time_utils import VIENNA

DEMO_DIR = Path(__file__).resolve().parent.parent / "demo"
INQUIRY_DIR = DEMO_DIR / "inquiries"
HISTORY_DIR = DEMO_DIR / "history"
REPLY_DIR = DEMO_DIR / "replies"
TENDER_DIR = DEMO_DIR / "tender"

# the demo wholesaler (fictional): its own mail domain makes the
# Innendienst forward of #09 an INTERNAL forward (INTERNAL_DOMAINS)
INTERNAL_DOMAIN = "alpenarmatur.example.at"
DEMO_FROM = "angebote@alpenarmatur.example.at"
HISTORY_APPROVER = "t.berger@alpenarmatur.example.at"
FALLBACK_REVIEWER = "vertrieb@alpenarmatur.example.at"
BASELINE_NOTE = "DEMO – fiktiver Ausgangswert (Diagnose-Interview)"
BASELINE_HOURS = Decimal("26")
FOLLOWUP_FAST_FORWARD_DAYS = 5          # D3 reminder + D5 customer draft
LANGUAGES = ("de", "en")
DEFAULT_LANG = "de"


@dataclass(frozen=True)
class Story:
    key: str
    file: str                  # file name in the German edition
    moment: str
    rest: str                  # the natural resting state after `run`
    file_en: str | None = None  # English edition (None = same name)

    def filename(self, lang: str = DEFAULT_LANG) -> str:
        return self.file_en if lang == "en" and self.file_en else self.file


STORY = (
    Story("01", "01_wasserverband_sonnleiten.eml",
          "Saubere E-Mail: vollautomatisch zugeordnet und bepreist, "
          "Lieferadresse", "in_review"),
    Story("02", "02_kessler_excel.eml",
          "Feindliche Excel-Liste: Titelzeilen, Zoll-Maße, Zwischensumme, "
          "Werkstoff nur in der Fußnote", "in_review"),
    Story("03", "03_brandl_pdf.eml",
          "Natives PDF (LV-Auszug) mit Temperaturen: T-max-Begründung und "
          "ein ausgeschlossener Kandidat", "in_review"),
    Story("04", "04_moser_foto.eml",
          "Foto einer handschriftlichen Liste (OCR); Werkstoff fehlt -> "
          "Rückfrage-Entwurf", "gap_check", file_en="04_moser_photo.eml"),
    Story("05", "05_brunner_rabattgruppe.eml",
          "Rabattgruppe ersetzt Stammrabatt + Mindestmargen-Alarm",
          "in_review", file_en="05_brunner_discount_group.eml"),
    Story("06", "06_steiner_nachbestellung.eml",
          "Rabatt-Historie: Kunde erhielt zuletzt 3× 8 % — aktuell 12 %",
          "in_review", file_en="06_steiner_reorder.eml"),
    Story("07", "07_steiner_wie_letztes_mal.eml",
          "'wie letztes Mal': Bezug auf das zuletzt gesendete Angebot",
          "awaiting_clarification",
          file_en="07_steiner_same_as_last_time.eml"),
    Story("08", "08_hofer_artikelnummern.eml",
          "Artikelnummern: exakt zugeordnet + Zahlendreher als "
          "'Tippfehler?'-Vorschlag", "in_review",
          file_en="08_hofer_article_numbers.eml"),
    Story("09", "09_gruber_weiterleitung_leitner.eml",
          "Interne Weiterleitung -> Original-Kundin; versendet, Kundin "
          "bestellt -> Vorschlag 'gewonnen'", "sent",
          file_en="09_gruber_forward_leitner.eml"),
    # the foreign-language inquiry: English in the German edition, German
    # in the English one (the detection scene keeps its contrast)
    Story("10", "10_nordic_englisch.eml",
          "Fremdsprachige Anfrage (Sprach-Hinweis); versendet, Nachfassen "
          "fällig", "sent", file_en="10_nordic_german.eml"),
    Story("11", "11_sonnberg_plausibilitaet.eml",
          "Plausibilitätsfalle: Kugelhahn DN150 mit Innengewinde -> "
          "Wert prüfen", "gap_check", file_en="11_sonnberg_plausibility.eml"),
    Story("12", "12_wagner_rueckfrage.eml",
          "Rückfrage-Mail wartet auf Freigabe (vorletzte Szene)",
          "gap_check", file_en="12_wagner_clarification.eml"),
)
# Haustechnik Steiner's earlier quotes: sent at 8 % Stammrabatt (same
# file names in both editions)
HISTORY = (
    ("H1", "H1_steiner_lindenhof.eml", "won", None, None),
    ("H2", "H2_steiner_seeblick.eml", "lost", "preis",
     "Mitbewerber 3 % günstiger (fiktiv)"),
    ("H3", "H3_steiner_kindergarten.eml", "won", None, None),
)
REPLY_09 = "09_leitner_bestellung.eml"
REPLY_12 = "12_wagner_antwort.eml"
REPLIES = {"09": {"de": REPLY_09, "en": "09_leitner_order.eml"},
           "12": {"de": REPLY_12, "en": "12_wagner_reply.eml"}}
RULE_FILES = {"de": ("preisregeln_historie.yaml", "preisregeln.yaml"),
              "en": ("price_rules_history.yaml", "price_rules.yaml")}


@dataclass(frozen=True)
class Dataset:
    """One edition of the demo data: where its mails and rule files live.
    The customer master (kunden.csv) and the tender scene are shared —
    company names, notices and criteria are data, not language."""
    lang: str
    root: Path

    @property
    def inquiry_dir(self) -> Path:
        return self.root / "inquiries"

    @property
    def history_dir(self) -> Path:
        return self.root / "history"

    @property
    def reply_dir(self) -> Path:
        return self.root / "replies"

    @property
    def customers(self) -> Path:
        return DEMO_DIR / "kunden.csv"

    @property
    def rules_history(self) -> Path:
        return self.root / RULE_FILES[self.lang][0]

    @property
    def rules(self) -> Path:
        return self.root / RULE_FILES[self.lang][1]

    def story_path(self, story: Story) -> Path:
        return self.inquiry_dir / story.filename(self.lang)

    def history_path(self, name: str) -> Path:
        return self.history_dir / name

    def reply_path(self, key: str) -> Path:
        return self.reply_dir / REPLIES[key][self.lang]


def requested_language(explicit: str | None = None) -> str | None:
    """The edition the operator asked for: --lang, else DEMO_LANG, else
    None (the caller decides the default)."""
    code = (explicit or os.environ.get("DEMO_LANG") or "").strip().lower()
    return code or None


def dataset(lang: str | None = None) -> Dataset:
    code = requested_language(lang) or DEFAULT_LANG
    if code not in LANGUAGES:
        raise DemoRefused(f"Unbekannte Demo-Sprache {code!r} — erlaubt: "
                          f"{', '.join(LANGUAGES)} (--lang oder DEMO_LANG)")
    return Dataset(code, DEMO_DIR if code == DEFAULT_LANG else DEMO_DIR / code)


def loaded_language(session) -> str | None:
    """The edition the last reset loaded, read off the data itself (the
    seed catalogue's names) — never a side file that could drift from
    the database it describes."""
    from scripts.seed import catalog_language
    return catalog_language(session)

_MESSAGE_ID_RE = re.compile(rb"^Message-ID:\s*(<[^>]+>)", re.I | re.M)


class DemoRefused(Exception):
    """A guard said no — the message says why and what to do."""


# ------------------------------------------------------------------ queue

@dataclass
class _Job:
    stage: str
    func: object
    args: tuple
    kwargs: dict


@dataclass
class InlineQueue:
    """Executes what the stages enqueue, synchronously and in order —
    the same job functions the RQ worker runs, one transaction each.
    Live LLM hiccups are retried (429: at least two minutes apart); a
    recording miss is never retried (it can only miss again) and a
    failure leaves its inquiry where it stopped, reported at the end."""
    pending: deque = field(default_factory=deque)
    scheduled: list = field(default_factory=list)
    failures: list = field(default_factory=list)
    done: list = field(default_factory=list)
    verbose: bool = False
    sleep: object = time.sleep

    def enqueue(self, stage, func, *args, job_timeout=None, **kwargs):
        kwargs.pop("job_id", None)
        self.pending.append(_Job(stage, func, args, kwargs))
        return SimpleNamespace(id=f"inline-{uuid.uuid4().hex[:8]}")

    def enqueue_at(self, stage, when, func, *args, job_timeout=None,
                   **kwargs):
        self.scheduled.append((stage, when, getattr(func, "__name__",
                                                    str(func)), args))
        return SimpleNamespace(id=f"scheduled-{uuid.uuid4().hex[:8]}")

    def drain(self):
        while self.pending:
            self._run(self.pending.popleft())

    def _run(self, job: _Job):
        name = getattr(job.func, "__name__", str(job.func))
        attempt = 0
        while True:
            attempt += 1
            try:
                result = job.func(*job.args, **job.kwargs)
            except Exception as exc:          # noqa: BLE001 — reported
                delay = self._retry_delay(exc, attempt)
                if delay is None:
                    self.failures.append(
                        (name, job.args, f"{type(exc).__name__}: {exc}"))
                    print(f"  FEHLER {name}{job.args}: "
                          f"{type(exc).__name__}: {str(exc)[:300]}",
                          file=sys.stderr)
                    return
                print(f"  {name}: {type(exc).__name__} — neuer Versuch in "
                      f"{delay} s ({attempt}. Versuch fehlgeschlagen)",
                      file=sys.stderr)
                self.sleep(delay)
                continue
            self.done.append((name, job.args, result))
            if self.verbose:
                print(f"  {name}: {result}")
            return

    @staticmethod
    def _retry_delay(exc, attempt) -> int | None:
        from app.classify import ClassifyInvalid
        from app.drafting import DraftInvalid
        from app.extraction import ExtractionInvalid
        from app.llm import LlmCallFailed, RecordingMissing, is_recorded
        if isinstance(exc, RecordingMissing) or is_recorded():
            return None
        if isinstance(exc, LlmCallFailed):
            if "429" in str(exc):
                return 150 if attempt <= 8 else None
            return 30 if attempt <= 4 else None
        if isinstance(exc, (ExtractionInvalid, DraftInvalid,
                            ClassifyInvalid)):
            return 5 if attempt <= 3 else None
        return None


class inline_queue:
    """Context manager: app.workers.queue.enqueue/enqueue_at -> an
    InlineQueue for the duration (every stage imports them at call time,
    so nothing reaches Redis)."""

    def __init__(self, verbose: bool = False):
        self.queue = InlineQueue(verbose=verbose)

    def __enter__(self) -> InlineQueue:
        import app.workers.queue as transport
        self._saved = (transport.enqueue, transport.enqueue_at)
        transport.enqueue = self.queue.enqueue
        transport.enqueue_at = self.queue.enqueue_at
        return self.queue

    def __exit__(self, *exc):
        import app.workers.queue as transport
        transport.enqueue, transport.enqueue_at = self._saved
        return False


# ----------------------------------------------------------------- guards

def foreign_inquiries(session) -> list[str]:
    """Senders of inquiries that are not synthetic — real data a demo
    reset would destroy (no sender at all counts as real: a phone
    capture of a real customer)."""
    from app.models import InboundMessage, Inquiry
    found = []
    rows = session.execute(
        select(Inquiry.id, Inquiry.sender_email)).all()
    envelopes = {}
    for inquiry_id, sender in session.execute(
            select(InboundMessage.inquiry_id, InboundMessage.sender_email)
            .where(InboundMessage.inquiry_id.is_not(None))).all():
        envelopes.setdefault(inquiry_id, []).append(sender)
    for inquiry_id, sender in rows:
        addresses = [sender] + [a for a in envelopes.get(inquiry_id, [])
                                if a]
        if not all(synthetic_address(a) for a in addresses):
            found.append(sender or "(ohne Absender)")
    return found


def catalog_reasons(session) -> list[str]:
    """The story's matches assume the seed catalog: another active batch
    that is newer would be pinned instead (newest active wins)."""
    from app.models import CatalogImportBatch
    from scripts.seed import SEED_BATCH_FILENAME
    seed_batch = session.execute(select(CatalogImportBatch).where(
        CatalogImportBatch.source_filename == SEED_BATCH_FILENAME)
    ).scalars().first()
    others = session.execute(select(CatalogImportBatch).where(
        CatalogImportBatch.active,
        CatalogImportBatch.source_filename != SEED_BATCH_FILENAME)
    ).scalars().all()
    newer = [b for b in others if seed_batch is None
             or b.created_at > seed_batch.created_at]
    if newer:
        return [f"aktiver Katalog '{newer[0].source_filename}' ist neuer "
                f"als der Demo-Katalog — die Zuordnung liefe gegen ihn "
                f"(den Katalog-Import deaktivieren oder --force)"]
    return []


def guard(session, force: bool, *, wiping: bool) -> None:
    reasons = environment_reasons() + catalog_reasons(session)
    if wiping:
        foreign = foreign_inquiries(session)
        if foreign:
            sample = ", ".join(sorted(set(foreign))[:3])
            reasons.append(f"{len(foreign)} Vorgang/Vorgänge mit echten "
                           f"Absendern (z. B. {sample}) würden gelöscht")
    if reasons and not force:
        raise DemoRefused(
            "Abbruch — diese Datenbank sieht nicht nach einer Demo-Box "
            "aus:\n  - " + "\n  - ".join(reasons)
            + "\nNur wenn das wirklich die Demo-Datenbank ist: --force")


def require_mail_sink() -> None:
    from app import mailsink
    if not mailsink.active():
        smtp = (" SMTP_HOST ist gesetzt — ohne Sink gingen Angebote und "
                "Rückfragen per SMTP hinaus." if settings.smtp_host else "")
        raise DemoRefused(
            "Mail-Sink ist nicht aktiv (MAIL_SINK_DIR leer): die Demo "
            "versendet Angebote und Rückfragen, und während einer Demo darf "
            "keine echte Mail das Haus verlassen." + smtp
            + " In .env MAIL_SINK_DIR=outbox setzen.")


def require_llm() -> None:
    from app.llm import configured, is_recorded
    if not configured():
        raise DemoRefused(
            "Kein LLM-Zugang konfiguriert. Für die Demo: "
            "LLM_PROVIDER=recorded LLM_RECORDINGS_DIR=demo/recordings "
            "LLM_MODEL=kimi-k3 (aufgezeichnete Antworten, keine "
            "Live-Aufrufe).")
    if is_recorded() and not Path(settings.llm_recordings_dir).is_dir():
        raise DemoRefused(
            f"LLM_RECORDINGS_DIR={settings.llm_recordings_dir} existiert "
            f"nicht (Arbeitsverzeichnis {Path.cwd()})")


def use_demo_settings() -> None:
    """For this process only (the live stack keeps its .env values):
    the Innendienst forward (#09) needs the demo wholesaler's own domain
    in INTERNAL_DOMAINS, and the mails the demo writes into the sink
    carry the fictional sender unless MAIL_SINK_FROM names one."""
    current = settings.internal_domain_list
    if INTERNAL_DOMAIN not in current:
        settings.internal_domains = ",".join(
            sorted(current | {INTERNAL_DOMAIN}))
    if not settings.mail_sink_from.strip():
        settings.mail_sink_from = DEMO_FROM


def demo_reviewer() -> str:
    """The human the storyline's approvals are recorded for: the first
    REVIEWER_EMAILS entry (the person who logs in for the demo)."""
    first = [e.strip().lower() for e in settings.reviewer_emails.split(",")
             if e.strip()]
    return first[0] if first else FALLBACK_REVIEWER


# --------------------------------------------------------------- helpers

def message_id_of(raw: bytes) -> str:
    match = _MESSAGE_ID_RE.search(raw)
    if not match:
        raise ValueError("Demo-Mail ohne Message-ID")
    return match.group(1).decode("ascii")


def inquiry_for_file(session, path: Path):
    from app.models import InboundMessage, Inquiry
    message = session.execute(select(InboundMessage).where(
        InboundMessage.message_id_header == message_id_of(
            path.read_bytes()))).scalars().first()
    if message is None or message.inquiry_id is None:
        return None
    return session.get(Inquiry, message.inquiry_id)


def ingest_file(path: Path, extra_headers: dict | None = None):
    """intake core, one transaction — the mailbox path."""
    from app.intake import ingest_eml
    raw = path.read_bytes()
    if extra_headers:
        head = "".join(f"{name}: {value}\r\n"
                       for name, value in extra_headers.items())
        raw = head.encode("ascii") + raw
    session = SessionLocal()
    try:
        result = ingest_eml(session, raw)
        session.commit()
        return result
    finally:
        session.close()


def continue_pipeline(queue: InlineQueue, inquiry_id) -> str | None:
    """Arm the job an inquiry's stage is waiting for (re-runs, a stage
    that failed before): the resting states arm nothing."""
    from app.models import Clarification, Inquiry
    from app.workers.extraction import extract_inquiry
    from app.workers.gap_check import run_gap_check
    from app.workers.matching import run_matching
    from app.workers.parsing import parse_inquiry
    from app.workers.pricing import run_pricing
    session = SessionLocal()
    try:
        inquiry = session.get(Inquiry, inquiry_id)
        status = inquiry.status
        # a round of THIS wait (earlier rounds are sent, answered or
        # superseded): without one, the gap-check run never finished
        drafted = session.execute(select(Clarification.id).where(
            Clarification.inquiry_id == inquiry_id,
            Clarification.status.in_(("draft", "approved", "sending")))
            .limit(1)).first()
    finally:
        session.close()
    job = {"received": ("parsing", parse_inquiry),
           "extracting": ("extraction", extract_inquiry),
           "matching": ("matching", run_matching),
           "pricing": ("pricing", run_pricing)}.get(status)
    if status == "gap_check" and drafted is None:
        job = ("gap_check", run_gap_check)
    if job is None:
        return None
    queue.enqueue(job[0], job[1], str(inquiry_id))
    return job[0]


def feed(queue: InlineQueue, path: Path) -> uuid.UUID | None:
    """One mail through intake and every stage it triggers."""
    from app.workers.intake import dispatch
    result = ingest_file(path)
    if result.status == "created":
        dispatch(result)
    elif result.inquiry_id is not None:
        continue_pipeline(queue, result.inquiry_id)
    queue.drain()
    return result.inquiry_id


def approve(inquiry_id, reviewer: str) -> bool:
    """Domain approval handler (human gate, quote mail, follow-up
    rows) — only while the inquiry waits in review."""
    from app.models import Inquiry
    from app.review import approve_and_send
    session = SessionLocal()
    try:
        if session.get(Inquiry, inquiry_id).status != "in_review":
            return False
        approve_and_send(session, inquiry_id, reviewer)
        session.commit()
        return True
    finally:
        session.close()


def record_outcome(inquiry_id, outcome, reviewer, reason=None,
                   note=None) -> bool:
    from app.models import Inquiry
    from app.review import set_outcome
    session = SessionLocal()
    try:
        if session.get(Inquiry, inquiry_id).status != "sent":
            return False
        set_outcome(session, inquiry_id, outcome, reviewer,
                    loss_reason=reason, note=note)
        session.commit()
        return True
    finally:
        session.close()


def apply_rules(session, path: Path) -> int:
    from scripts.import_price_rules import apply, load_rules_file, plan
    return apply(session, plan(session, load_rules_file(path)))


def quote_message_id(session, inquiry_id) -> str | None:
    from app.models import OutboundMessage
    row = session.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == inquiry_id,
        OutboundMessage.clarification_id.is_(None))
        .order_by(OutboundMessage.sent_at.desc())).scalars().first()
    return row.message_id_header if row else None


def clarification_message_id(session, inquiry_id) -> str | None:
    from app.models import Clarification, OutboundMessage
    row = session.execute(select(OutboundMessage).join(
        Clarification, OutboundMessage.clarification_id == Clarification.id)
        .where(OutboundMessage.inquiry_id == inquiry_id)
        .order_by(OutboundMessage.sent_at.desc())).scalars().first()
    return row.message_id_header if row else None


def purge_sink(session) -> int:
    """The sunk mails of every inquiry about to be wiped (the Art.-17
    purge's own matching: X-Sink-Inquiry tag or recorded Message-ID)."""
    from app import mailsink
    from app.models import Inquiry, OutboundMessage
    removed = 0
    ids = session.execute(select(Inquiry.id)).scalars().all()
    for inquiry_id in ids:
        msgids = session.execute(select(OutboundMessage.message_id_header)
                                 .where(OutboundMessage.inquiry_id
                                        == inquiry_id)).scalars().all()
        deleted, _ = mailsink.purge_inquiry(inquiry_id, msgids)
        removed += deleted
    return removed


# ---------------------------------------------------------------- commands

def cmd_reset(force: bool = False, verbose: bool = False,
              lang: str | None = None) -> int:
    from scripts.import_customers import import_customers, read_rows
    from scripts.seed import add_field_matrix, ensure_seed_catalog, wipe_inquiry_side
    ds = dataset(lang)
    require_mail_sink()
    require_llm()
    use_demo_settings()
    session = SessionLocal()
    try:
        guard(session, force, wiping=True)
        sunk = purge_sink(session)
        wipe_inquiry_side(session)
        # the catalogue's language IS the marker of the loaded edition
        _, products = ensure_seed_catalog(session, lang=ds.lang)
        add_field_matrix(session)
        report = import_customers(session,
                                  read_rows(ds.customers.read_bytes()))
        rules = apply_rules(session, ds.rules_history)
        session.commit()
    finally:
        session.close()
    print(f"Zurückgesetzt ({ds.lang}): Vorgänge gelöscht ({sunk} Mails aus "
          f"dem Postausgang), Demo-Katalog {len(products)} Artikel, "
          f"{report.customers_created} Kunden, {rules} Preisregel(n)")
    for warning in report.warnings:
        print(f"  Hinweis Kundenimport: {warning}")

    with inline_queue(verbose) as queue:
        for _key, name, outcome, reason, note in HISTORY:
            inquiry_id = feed(queue, ds.history_path(name))
            if inquiry_id is None:
                continue
            approve(inquiry_id, HISTORY_APPROVER)
            record_outcome(inquiry_id, outcome, HISTORY_APPROVER, reason,
                           note)
        failures = list(queue.failures)
    session = SessionLocal()
    try:
        rules = apply_rules(session, ds.rules)
        session.commit()
    finally:
        session.close()
    print(f"Historie: {len(HISTORY)} Angebote an Haustechnik Steiner "
          f"(8 % Stammrabatt) gesendet; aktuelle Preisregeln "
          f"eingespielt ({rules} Version(en))")
    return _report_failures(failures)


def cmd_load(force: bool = False, lang: str | None = None) -> int:
    """Ingest the 12 storyline mails only — they wait at 'Eingegangen'
    until `run` (or nothing) processes them."""
    ds = dataset(lang)
    use_demo_settings()
    session = SessionLocal()
    try:
        guard(session, force, wiping=False)
        _require_reset(session, ds)
    finally:
        session.close()
    for story in STORY:
        result = ingest_file(ds.story_path(story))
        print(f"{story.key} {story.filename(ds.lang)}: {result.status}")
    return 0


def _require_reset(session, ds: Dataset) -> None:
    """The base data of THIS edition is loaded: customers present and the
    catalogue in the selected language. A German mail set on English
    catalogue names (or the reverse) would send mixed-language quotes —
    refused, never mixed."""
    from app.models import Customer
    known = session.execute(select(Customer.id).where(
        Customer.erp_customer_no == "30106")).first()
    if known is None:
        raise DemoRefused("Demo-Stammdaten fehlen — erst "
                          f"`python -m scripts.demo reset --lang {ds.lang}` "
                          "ausführen")
    loaded = loaded_language(session)
    if loaded != ds.lang:
        raise DemoRefused(
            f"Geladene Demo-Sprache: {loaded or 'unbekannt'}, gewählt: "
            f"{ds.lang} — erst `python -m scripts.demo reset --lang "
            f"{ds.lang}` ausführen (oder --lang {loaded or 'de'} wählen)")


def cmd_run(force: bool = False, only: list[str] | None = None,
            verbose: bool = False, lang: str | None = None) -> int:
    ds = dataset(lang)
    require_mail_sink()
    require_llm()
    use_demo_settings()
    session = SessionLocal()
    try:
        guard(session, force, wiping=False)
        _require_reset(session, ds)
    finally:
        session.close()
    reviewer = demo_reviewer()
    selected = [s for s in STORY if not only or s.key in only]
    with inline_queue(verbose) as queue:
        for story in selected:
            inquiry_id = feed(queue, ds.story_path(story))
            print(f"{story.key} {story.filename(ds.lang)}: "
                  f"{_status_of(inquiry_id)}")
        keys = {s.key for s in selected}
        if "09" in keys:
            _lifecycle_order(queue, reviewer, ds)
        if "10" in keys:
            _lifecycle_followups(queue, reviewer, ds)
        failures = list(queue.failures)
    _kpi()
    return _report_failures(failures)


def _status_of(inquiry_id) -> str:
    if inquiry_id is None:
        return "—"
    from app.models import Inquiry
    session = SessionLocal()
    try:
        return session.get(Inquiry, inquiry_id).status
    finally:
        session.close()


def _story_inquiry(key: str, ds: Dataset | None = None):
    story = next(s for s in STORY if s.key == key)
    ds = ds or dataset()
    session = SessionLocal()
    try:
        inquiry = inquiry_for_file(session, ds.story_path(story))
        return inquiry.id if inquiry is not None else None
    finally:
        session.close()


def _lifecycle_order(queue: InlineQueue, reviewer: str,
                     ds: Dataset | None = None) -> None:
    """#09: approved + sent, then the customer's order arrives on the
    quote thread -> one classify call -> the 'gewonnen' proposal."""
    from app.workers.intake import dispatch
    ds = ds or dataset()
    inquiry_id = _story_inquiry("09", ds)
    if inquiry_id is None:
        return
    if approve(inquiry_id, reviewer):
        print("09: Angebot freigegeben und versendet (Postausgang)")
    session = SessionLocal()
    try:
        thread = quote_message_id(session, inquiry_id)
    finally:
        session.close()
    if thread is None:
        return
    result = ingest_file(ds.reply_path("09"),
                         {"In-Reply-To": thread, "References": thread})
    dispatch(result)
    queue.drain()
    print("09: Bestellung der Kundin eingegangen -> Vorschlag erstellt")


def _lifecycle_followups(queue: InlineQueue, reviewer: str,
                         ds: Dataset | None = None) -> None:
    """#10: approved + sent, then the follow-up chain fast-forwarded
    FOLLOWUP_FAST_FORWARD_DAYS days (scripts.followups_run --as-of)."""
    from app.models import Quote
    from app.workers.followup import draft_followup_job
    from scripts.followups_run import due_touches
    inquiry_id = _story_inquiry("10", ds or dataset())
    if inquiry_id is None:
        return
    if approve(inquiry_id, reviewer):
        print("10: Angebot freigegeben und versendet (Postausgang)")
    session = SessionLocal()
    try:
        quote = session.execute(select(Quote).where(
            Quote.inquiry_id == inquiry_id, Quote.sent_at.is_not(None))
            .order_by(Quote.version.desc())).scalars().first()
        if quote is None:
            return
        day = (quote.sent_at.astimezone(VIENNA).date()
               + timedelta(days=FOLLOWUP_FAST_FORWARD_DAYS))
        as_of = datetime.combine(day, dtime(23, 59, 59), VIENNA)
        rows = due_touches(session, as_of, inquiry_id)
    finally:
        session.close()
    for followup, _ in rows:
        print(f"10: Nachfassen Kontakt {followup.touch_no} "
              f"({followup.kind}): {draft_followup_job(str(followup.id))}")


def _kpi() -> None:
    """KPI baseline (only when none exists — a real one is never
    superseded) and the current month's one-pager, rendered from the
    same function the /kpis/report.pdf route uses."""
    from app import rawstore
    from app.kpi import baseline_history, month_key, set_baseline
    from app.kpi_report import report_for_month
    session = SessionLocal()
    try:
        if not baseline_history(session):
            # a fictional actor: the row outlives every reset (a real
            # baseline is never superseded), so it must not carry the
            # address of whoever ran the first demo
            set_baseline(session, value_hours=BASELINE_HOURS,
                         measured_on=datetime.now(VIENNA).date(),
                         actor=HISTORY_APPROVER, note=BASELINE_NOTE)
            session.commit()
        key = month_key(datetime.now(timezone.utc))
        pdf = report_for_month(session, key)
    finally:
        session.close()
    target = rawstore.root() / "demo" / f"kpi_bericht_{key}.pdf"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(pdf)
    print(f"KPI-Monatsbericht {key}: {rawstore.relativize(target)}")


def cmd_reply(approve_first: bool = False, verbose: bool = False,
              lang: str | None = None) -> int:
    """The finale: Gebäudetechnik Wagner answers the clarification of
    #12 -> routed to the same inquiry, the whole conversation re-read,
    matched, priced, back in review."""
    from app.models import Clarification
    from app.workers.intake import dispatch
    ds = dataset(lang)
    require_mail_sink()
    require_llm()
    use_demo_settings()
    session = SessionLocal()
    try:
        _require_reset(session, ds)
    finally:
        session.close()
    inquiry_id = _story_inquiry("12", ds)
    if inquiry_id is None:
        raise DemoRefused(f"Vorgang 12 fehlt — erst `demo run --lang "
                          f"{ds.lang}`")
    session = SessionLocal()
    try:
        round_ = session.execute(select(Clarification).where(
            Clarification.inquiry_id == inquiry_id)
            .order_by(Clarification.round_no.desc())).scalars().first()
        status = round_.status if round_ else None
        round_id = round_.id if round_ else None
    finally:
        session.close()
    with inline_queue(verbose) as queue:
        if status == "draft":
            if not approve_first:
                raise DemoRefused(
                    "Die Rückfrage von Vorgang 12 ist noch nicht "
                    "freigegeben — in der Oberfläche 'Freigeben & senden' "
                    "klicken (oder --approve)")
            from app.main import approve_clarification
            s = SessionLocal()
            try:
                approve_clarification(round_id, session=s,
                                      reviewer=demo_reviewer())
            finally:
                s.close()
            queue.drain()                     # the send job -> sink
        session = SessionLocal()
        try:
            thread = clarification_message_id(session, inquiry_id)
        finally:
            session.close()
        if thread is None:
            raise DemoRefused("Rückfrage von Vorgang 12 ist noch nicht "
                              "versendet (Worker läuft? Postausgang "
                              "prüfen)")
        result = ingest_file(ds.reply_path("12"),
                             {"In-Reply-To": thread, "References": thread})
        if result.status == "duplicate":
            continue_pipeline(queue, result.inquiry_id)
        else:
            dispatch(result)
        queue.drain()
        failures = list(queue.failures)
    print(f"12: Antwort des Kunden eingearbeitet -> "
          f"{_status_of(inquiry_id)}")
    return _report_failures(failures)


def _report_failures(failures) -> int:
    if not failures:
        return 0
    print(f"\n{len(failures)} Schritt(e) fehlgeschlagen — die betroffenen "
          f"Vorgänge stehen in ihrer Stufe:", file=sys.stderr)
    for name, args, error in failures:
        print(f"  {name}{args}: {error[:300]}", file=sys.stderr)
    return 1


# ----------------------------------------------------------------- status

def collect_status(lang: str | None = None) -> dict:
    """Without --lang/DEMO_LANG the status follows the LOADED edition (a
    `demo status` after `reset --lang en` shows the English rows)."""
    from sqlalchemy import func

    from app import mailsink
    from app.models import Clarification, FollowUp, LlmCall
    session = SessionLocal()
    try:
        loaded = loaded_language(session)
        ds = dataset(requested_language(lang) or loaded or DEFAULT_LANG)
        out = {"database": database_name(),
               "base_url": settings.base_url,
               "llm_provider": settings.llm_provider or None,
               "mail_sink": mailsink.active(),
               "language": ds.lang, "loaded_language": loaded,
               "inquiries": {}, "history": {}}
        for story in STORY:
            inquiry = inquiry_for_file(session, ds.story_path(story))
            out["inquiries"][story.key] = _row(session,
                                              story.filename(ds.lang),
                                              story.moment, story.rest,
                                              inquiry)
        for key, name, outcome, _, _ in HISTORY:
            inquiry = inquiry_for_file(session, ds.history_path(name))
            out["history"][key] = _row(session, name, f"Historie ({outcome})",
                                       outcome, inquiry)
        out["loaded"] = any(row["status"] for row in
                            out["inquiries"].values())
        ids = [uuid.UUID(r["id"]) for r in list(out["inquiries"].values())
               + list(out["history"].values()) if r["id"]]
        calls = session.execute(
            select(LlmCall.provider, LlmCall.success, func.count())
            .where(LlmCall.inquiry_id.in_(ids))
            .group_by(LlmCall.provider, LlmCall.success)).all() if ids else []
        out["llm_calls"] = [{"provider": p, "success": s, "count": n}
                            for p, s, n in calls]
        out["drafts_waiting"] = session.execute(
            select(func.count()).select_from(Clarification).where(
                Clarification.status == "draft")).scalar_one()
        out["followups_open"] = session.execute(
            select(func.count()).select_from(FollowUp).where(
                FollowUp.status.in_(("drafted", "due")))).scalar_one()
        out["outbox"] = len(mailsink.list_mails()) if mailsink.active() \
            else None
        out["tender"] = _tender_status(session)
        return out
    finally:
        session.close()


def _row(session, name, moment, rest, inquiry) -> dict:
    from app.models import Quote
    if inquiry is None:
        return {"file": name, "moment": moment, "expected": rest,
                "id": None, "status": None, "total_net": None}
    quote = session.execute(select(Quote).where(
        Quote.inquiry_id == inquiry.id).order_by(Quote.version.desc())
    ).scalars().first()
    return {"file": name, "moment": moment, "expected": rest,
            "id": str(inquiry.id), "status": inquiry.status,
            "url": f"{settings.base_url.rstrip('/')}/inquiries/{inquiry.id}",
            "total_net": (str(quote.total_net) if quote is not None
                          and quote.total_net is not None else None)}


def cmd_status(as_json: bool = False, lang: str | None = None) -> int:
    status = collect_status(lang)
    if as_json:
        print(json.dumps(status, ensure_ascii=False, indent=1))
        return 0
    print(f"Demo-Status · DB {status['database']} · Sprache "
          f"{status['language']} (geladen: "
          f"{status['loaded_language'] or '—'}) · LLM "
          f"{status['llm_provider'] or '—'} · Mail-Sink "
          f"{'aktiv' if status['mail_sink'] else 'AUS'}")
    if status["loaded_language"] not in (None, status["language"]):
        print(f"  HINWEIS: geladen ist die Ausgabe "
              f"'{status['loaded_language']}' — `run`/`reply` mit --lang "
              f"{status['language']} werden abgelehnt, bis `reset --lang "
              f"{status['language']}` gelaufen ist")
    print("Storyline:")
    for key, row in status["inquiries"].items():
        mark = ("✓" if row["status"] == row["expected"]
                else "·" if row["status"] is None else "!")
        print(f"  {mark} {key} {row['status'] or 'nicht geladen':<24} "
              f"{row['moment'][:70]}")
    print("Historie:")
    for key, row in status["history"].items():
        print(f"    {key} {row['status'] or 'fehlt':<24} {row['file']}")
    calls = ", ".join(f"{c['provider'] or 'live'}"
                      f"{'' if c['success'] else ' FEHLER'}: {c['count']}"
                      for c in status["llm_calls"]) or "keine"
    print(f"LLM-Aufrufe der Demo-Vorgänge: {calls}")
    print(f"Rückfrage-Entwürfe offen: {status['drafts_waiting']} · "
          f"Nachfassen offen: {status['followups_open']} · Postausgang: "
          f"{status['outbox'] if status['outbox'] is not None else '—'}")
    for row in status["tender"]:
        print(f"Ausschreibung: {row['title'][:60]} — {row['verdict']} "
              f"({row['status']}) {row['url']}")
    return 0


def cmd_outbox() -> int:
    from app import mailsink
    if not mailsink.active():
        print("Mail-Sink ist nicht aktiv (MAIL_SINK_DIR leer)")
        return 1
    mails = mailsink.list_mails()
    for mail in mails:
        stamp = datetime.fromisoformat(mail["time"]).astimezone(VIENNA)
        print(f"{stamp:%d.%m.%Y %H:%M}  {mail['kind']:<13} "
              f"{mail['to'][:44]:<44} {mail['subject']}")
    print(f"{len(mails)} Mail(s) im Postausgang "
          f"({mailsink.sink_dir()})")
    return 0


# ----------------------------------------------------------------- tender

def _tender_status(session) -> list[dict]:
    from app.models import TenderNotice, TenderProcedure
    from app.tenders.procedure import procedure_key_for
    out = []
    for entry in _story_procedures():
        notice = session.execute(select(TenderNotice).where(
            TenderNotice.source == entry["source"],
            TenderNotice.source_notice_id == entry["source_notice_id"])
        ).scalars().first()
        if notice is None:
            continue
        procedure = session.execute(select(TenderProcedure).where(
            TenderProcedure.procedure_key == procedure_key_for(notice))
        ).scalars().first()
        if procedure is None:
            continue
        out.append({"id": str(procedure.id), "title": procedure.title or "",
                    "status": procedure.status,
                    "verdict": procedure.verdict, "rolle": entry["rolle"],
                    "url": f"{settings.base_url.rstrip('/')}/tenders/"
                           f"{procedure.id}"})
    return out


def _story_procedures() -> list[dict]:
    path = TENDER_DIR / "story.json"
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))["procedures"]


def cmd_tender(force: bool = False) -> int:
    from scripts import demo_tender
    session = SessionLocal()
    try:
        guard(session, force, wiping=False)
    finally:
        session.close()
    return demo_tender.run(_story_procedures())


# ------------------------------------------------------------------- main

LANG_HELP = ("Ausgabe des Demo-Datensatzes: de (Standard) oder en; "
             "sonst DEMO_LANG aus der Umgebung")


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="scripts.demo", description=__doc__.splitlines()[0])
    ap.add_argument("--lang", choices=LANGUAGES, default=None,
                    help=LANG_HELP)
    sub = ap.add_subparsers(dest="command", required=True)
    parsers = {}
    for name in ("reset", "load", "run", "tender"):
        p = parsers[name] = sub.add_parser(name)
        p.add_argument("--force", action="store_true",
                       help="Produktions-Schutz übergehen (nur Demo-DB!)")
        if name in ("reset", "run"):
            p.add_argument("-v", "--verbose", action="store_true")
        if name == "run":
            p.add_argument("--only", help="nur diese Vorgänge, z. B. "
                                          "01,02,09")
    status = parsers["status"] = sub.add_parser("status")
    status.add_argument("--json", action="store_true")
    parsers["outbox"] = sub.add_parser("outbox")
    reply = parsers["reply"] = sub.add_parser("reply")
    reply.add_argument("--approve", action="store_true",
                       help="die Rückfrage von 12 vorher selbst freigeben")
    reply.add_argument("-v", "--verbose", action="store_true")
    # --lang is accepted before AND after the command (`demo reset --lang
    # en`); SUPPRESS keeps the sub-parser from overwriting the main value
    for p in parsers.values():
        p.add_argument("--lang", choices=LANGUAGES, default=argparse.SUPPRESS,
                       help=LANG_HELP)
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    lang = getattr(args, "lang", None)
    try:
        if args.command == "reset":
            return cmd_reset(args.force, args.verbose, lang)
        if args.command == "load":
            return cmd_load(args.force, lang)
        if args.command == "run":
            only = ([k.strip().zfill(2) for k in args.only.split(",")]
                    if args.only else None)
            return cmd_run(args.force, only, args.verbose, lang)
        if args.command == "status":
            return cmd_status(args.json, lang)
        if args.command == "outbox":
            return cmd_outbox()
        if args.command == "tender":
            return cmd_tender(args.force)
        return cmd_reply(args.approve, args.verbose, lang)
    except DemoRefused as exc:
        print(f"FEHLER: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

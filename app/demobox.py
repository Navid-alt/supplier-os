"""What makes a box, and a record on it, DEMO material.

Shared by the demo CLI's guards (scripts/demo.py) and the LLM recorder
(app.llm, LLM_RECORD_TO): both must tell synthetic demo data from real
people's data by the same rules.

  synthetic_address    a sender at example.*, *.example, *.test,
                       *.invalid, localhost (RFC 2606 names)
  environment_reasons  why this box looks like a customer box (database
                       name, https BASE_URL, SHADOW_MODE) — empty = demo
  recording_refusal    why a live LLM answer must NOT be written as a
                       recording (None = it may)
"""

import re

from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.config import settings

SYNTHETIC_DOMAINS = ("example", "test", "invalid", "localhost",
                     "example.com", "example.net", "example.org",
                     "example.at", "example.de", "example.ch")
PRODUCTION_NAME_RE = re.compile(r"prod|live|kunde|customer|pilot", re.I)


def synthetic_address(address: str | None) -> bool:
    if not address or "@" not in address:
        return False
    domain = address.rsplit("@", 1)[1].strip().lower().rstrip(".>")
    return any(domain == suffix or domain.endswith("." + suffix)
               for suffix in SYNTHETIC_DOMAINS)


def database_name() -> str:
    return make_url(settings.database_url).database or ""


def environment_reasons() -> list[str]:
    reasons = []
    name = database_name()
    if PRODUCTION_NAME_RE.search(name):
        reasons.append(f"Datenbankname '{name}' klingt nach Produktion")
    if (settings.base_url or "").lower().startswith("https://"):
        reasons.append("BASE_URL ist https:// — das ist eine Kundenbox, "
                       "keine Demo-Box")
    if settings.shadow_mode:
        reasons.append("SHADOW_MODE ist aktiv (Pilot-Schattenbetrieb)")
    return reasons


def inquiry_addresses(session, inquiry_id) -> list[str | None]:
    """The inquiry's sender plus every envelope sender of its messages
    (a missing inquiry sender counts: a phone capture of a real
    customer has none)."""
    from app.models import InboundMessage, Inquiry
    inquiry = session.get(Inquiry, inquiry_id)
    if inquiry is None:
        return [None]
    envelopes = session.execute(
        select(InboundMessage.sender_email)
        .where(InboundMessage.inquiry_id == inquiry_id)).scalars().all()
    return [inquiry.sender_email] + [a for a in envelopes if a]


def recording_refusal(session, inquiry_id) -> str | None:
    """A recording (LLM_RECORD_TO) holds the EXACT request — the
    customer's mail, attachments, names — outside the raw store, keyed
    by a hash, with no inquiry id: no retention scrub and no Art.-17
    purge can ever find it (review find: a purge reported success while
    the whole mail survived in a recording). So only data that is no
    person's data may be recorded: calls without an inquiry (tender
    publications, eval fixtures) and demo inquiries whose every sender
    is synthetic, on a box that is not a customer box. Diagnose samples
    are a prospect's data even when their senders were anonymized."""
    reasons = environment_reasons()
    if reasons:
        return reasons[0]
    if inquiry_id is None:
        return None
    from app.models import Inquiry
    inquiry = session.get(Inquiry, inquiry_id)
    if inquiry is None:
        return "Anfrage unbekannt"
    if inquiry.diagnostic_batch_id is not None:
        return "Diagnose-Probe eines Interessenten"
    if not all(synthetic_address(a)
               for a in inquiry_addresses(session, inquiry_id)):
        return "Anfrage mit echtem (oder ohne) Absender"
    return None

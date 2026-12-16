"""Error reporting (Sentry, EU region) — optional, dormant until
SENTRY_DSN is set; sentry_sdk is not even imported before that.

Privacy posture, because the payloads of this system are customer mail:
no default PII (no cookies, no auth headers, no client IPs), no local
variables in stack frames (a frame of the extraction worker holds the
whole email body), no request bodies, no performance tracing. A
before_send scrubber masks e-mail addresses anywhere in the event —
exception messages, log breadcrumbs, URLs — plus magic-link / session
token values, which are credentials. Use an EU-region project (DSN host
*.de.sentry.io) so events stay in the EU.

Initialized in the API (app/main.py) and in the RQ worker parent
(app/workers/rq_config.py, loaded via `rq worker -c`), before it forks
its work horses.
"""

import re

from app.config import settings

EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]+(?:@|%40)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*"
    r"\.[A-Za-z]{2,}")
TOKEN = re.compile(r"(?i)\b(token|session|sid)=[^&\s\"'#;]+")
MASK = "[entfernt]"


def scrub_text(value: str) -> str:
    value = EMAIL.sub(MASK, value)
    return TOKEN.sub(lambda m: f"{m.group(1)}={MASK}", value)


def _scrub(value):
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, dict):
        # keys too: extra/tags keyed by an address would leak otherwise
        return {(_scrub(k) if isinstance(k, str) else k): _scrub(v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_scrub(v) for v in value)
    return value


def scrub_event(event, hint=None):
    """before_send / before_send_transaction: walks the WHOLE event
    (breadcrumbs ride inside it), never drops it."""
    return _scrub(event)


def init_sentry(component: str) -> bool:
    """True when Sentry was initialized. No DSN = no import, no network."""
    if not settings.sentry_dsn:
        return False
    import sentry_sdk

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.sentry_environment or "production",
        send_default_pii=False,
        include_local_variables=False,
        max_request_body_size="never",
        before_send=scrub_event,
        before_send_transaction=scrub_event,
        # no traces_sample_rate: tracing stays OFF (not merely sampled
        # at 0 — that still propagates trace headers)
    )
    sentry_sdk.set_tag("component", component)
    return True

"""Central logging configuration for the API and RQ worker processes.

Provides timestamped stderr logging with per-request correlation IDs and
scrubs email addresses and session/magic-link token parameters from emitted
log output, matching the privacy posture of ``app.observability``.
"""

import logging
import os
from contextvars import ContextVar

from app.observability import scrub_text

LOG_FORMAT = "%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s"
LOG_DATEFMT = "%Y-%m-%dT%H:%M:%S%z"

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")


class RequestIdFilter(logging.Filter):
    """Attach the active request correlation ID to every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


class ScrubbingFormatter(logging.Formatter):
    """Formatter that masks email addresses and credential tokens."""

    def format(self, record: logging.LogRecord) -> str:
        if not hasattr(record, "request_id"):
            record.request_id = request_id_var.get()
        return scrub_text(super().format(record))


def configure_logging(level: str | None = None) -> None:
    """Configure root logging once for API and worker processes.

    Idempotent: leaves existing handlers (such as pytest's caplog) untouched.
    """
    raw_level = (level or os.getenv("LOG_LEVEL") or "INFO").strip().upper()
    resolved = logging.getLevelNamesMapping().get(raw_level, logging.INFO)

    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.addFilter(RequestIdFilter())
        handler.setFormatter(ScrubbingFormatter(LOG_FORMAT, datefmt=LOG_DATEFMT))
        root.addHandler(handler)
        root.setLevel(resolved)
    elif root.level == logging.NOTSET:
        root.setLevel(resolved)

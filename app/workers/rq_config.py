"""Worker-side startup hook, loaded by `rq worker -c app.workers.rq_config`
(docker-compose.yml). rq imports this module once in the worker PARENT,
before it forks a work horse per job, so the horses inherit an
initialized Sentry client (its RQ integration reports job failures and
flushes per job).

Deliberately defines NO UPPERCASE names: rq reads every uppercase
attribute of this module as a worker setting, and a SENTRY_DSN here
would make rq initialize Sentry a second time with its own defaults
(PII on, no scrubber).
"""

from app.logging_config import configure_logging
from app.observability import init_sentry

configure_logging()
init_sentry("worker")

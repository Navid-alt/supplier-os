"""Queue wiring. One named queue per pipeline stage.

A worker job is always the same shape:
    1. load the inquiry (and stage payload) from Postgres
    2. do exactly one stage's work
    3. write results + transition() in ONE transaction
    4. enqueue the next stage
Workers hold no state and never call each other directly.

Resilience policy (uniform for now, revisit per-stage when stages exist):
  - every job retries 3x with backoff 10s / 60s / 5min — covers provider
    outages and transient DB hiccups without human involvement
  - after final failure the job lands in RQ's FailedJobRegistry, which is
    surfaced at /ops/queues — a permanently failing inquiry must become a
    visible alert, never a silent disappearance
  - deterministic failures (schema validation of LLM output) also retry;
    wasteful for true bugs but harmless, and it keeps one policy to reason
    about until real traffic teaches us better
Scheduling: delayed jobs (follow-up cadence D3/5/12/20, clarification
expiry) use queue.enqueue_at / enqueue_in — REQUIRES the worker to run
with --with-scheduler (set in docker-compose.yml).
"""

import logging
from collections.abc import Callable
from datetime import datetime

from redis import Redis
from redis.exceptions import RedisError
from rq import Queue, Retry

from app.config import settings

logger = logging.getLogger(__name__)

# bounded socket timeouts: without them a firewalled/unpublished Redis
# port makes the first connection attempt block FOREVER (observed on the
# dev host where compose does not publish 6379) — a hung worker looks
# like a lost job, and a hung API request holds its DB session.
redis_conn = Redis.from_url(settings.redis_url,
                            socket_connect_timeout=5, socket_timeout=10)

STAGES = (
    "intake", "parsing", "extraction", "gap_check", "matching",
    "pricing", "drafting", "followup",
    # the tender radar's long daily run gets its own queue AND its own
    # worker container (compose: worker-tenders): on the shared worker an
    # approved clarification mail waited behind an hour-long poll
    "tenders",
)

DEFAULT_RETRY = Retry(max=3, interval=[10, 60, 300])
DEFAULT_TIMEOUT = 600  # seconds; generous for OCR-heavy parsing

queues: dict[str, Queue] = {name: Queue(name, connection=redis_conn) for name in STAGES}


def enqueue(stage: str, func, *args, job_timeout: int | None = None,
            **kwargs):
    if stage not in queues:
        raise ValueError(f"unknown stage queue: {stage}")
    return queues[stage].enqueue(
        func, *args,
        retry=DEFAULT_RETRY, job_timeout=job_timeout or DEFAULT_TIMEOUT,
        **kwargs,
    )


def enqueue_at(stage: str, when: datetime, func, *args,
               job_timeout: int | None = None, **kwargs):
    """Scheduled job (follow-ups, expiries). Worker must run --with-scheduler."""
    if stage not in queues:
        raise ValueError(f"unknown stage queue: {stage}")
    return queues[stage].enqueue_at(
        when, func, *args,
        retry=DEFAULT_RETRY, job_timeout=job_timeout or DEFAULT_TIMEOUT,
        **kwargs,
    )


def _matches_func(func_name: str | None, suffix: str) -> bool:
    name = func_name or ""
    if not name or not suffix:
        return False
    if suffix.startswith("."):
        return name.endswith(suffix)
    return name == suffix or name.endswith("." + suffix)


def _has_matching_job(job_ids: list[str], func_name_suffix: str) -> bool:
    """Inspect RQ job hashes for a matching function suffix while tolerating
    expired or corrupt/undeserializable jobs on shared queues (Redis I/O
    errors still propagate visibly)."""
    if not job_ids or not func_name_suffix:
        return False
    from redis.exceptions import RedisError
    from rq.job import Job

    try:
        jobs = Job.fetch_many(job_ids, connection=redis_conn)
    except (RedisError, OSError):
        raise
    except Exception:
        # One corrupt job hash breaks Job.fetch_many; fall back per ID so
        # one bad hash on a shared queue never blinds or crashes chain guards.
        jobs = []
        for jid in job_ids:
            try:
                jobs.append(Job.fetch(jid, connection=redis_conn))
            except (RedisError, OSError):
                raise
            except Exception:
                continue

    for job in jobs:
        if job is None:
            continue
        try:
            func_name = job.func_name
        except Exception:
            continue
        if _matches_func(func_name, func_name_suffix):
            return True
    return False


def chain_already_armed(func_name_suffix: str,
                        queue: str = "followup") -> bool:
    """True if a job matching `func_name_suffix` is already in `queue`'s
    ScheduledJobRegistry. Prevents RQ retries from multiplying self-arming
    chains."""
    from rq.registry import ScheduledJobRegistry

    registry = ScheduledJobRegistry(queue, connection=redis_conn)
    return _has_matching_job(list(registry.get_job_ids()), func_name_suffix)


def rearm_if_not_already_armed(stage: str, func, when: datetime, *,
                               job_timeout: int | None = None,
                               check: Callable[[], bool] | None = None):
    """Re-arm a self-chaining job unless one is already scheduled.

    RQ retries re-run the whole job, so every chain guards its re-arm.
    The guard is best-effort: if Redis is unreachable for the CHECK, the
    enqueue below fails visibly on the same connection — a chain never
    dies silently inside its own guard. Returns the job, or None when a
    run was already armed. `check` overrides the default registry lookup
    (used by chains with a custom guard)."""
    try:
        armed = (check() if check is not None
                 else chain_already_armed(func.__name__, queue=stage))
    except (RedisError, OSError) as exc:
        logger.warning("queue: chain guard for %s unavailable (%s), "
                       "re-arming anyway", func.__name__, exc)
        armed = False
    if armed:
        return None
    return enqueue_at(stage, when, func, job_timeout=job_timeout)


def chain_queued_or_running(func_name_suffix: str, queue: str) -> bool:
    """True if a job matching `func_name_suffix` is currently queued or
    executing in `queue`'s StartedJobRegistry."""
    from rq.registry import StartedJobRegistry

    q = Queue(queue, connection=redis_conn)
    job_ids = list(q.get_job_ids()) + list(
        StartedJobRegistry(queue, connection=redis_conn).get_job_ids()
    )
    return _has_matching_job(job_ids, func_name_suffix)

"""Readiness report for GET /health/ready (2026-09-25).

/health stays a shallow liveness probe (the process answers). Readiness
is what a monitor (Uptime Kuma) should alert on: the database answers,
Redis answers, and at least one RQ worker is alive — a stack whose
worker died accepts mail and shows the UI while nothing moves, which is
exactly the silent failure this endpoint exists to surface.

Unauthenticated like /health, so it carries states and NUMBERS only: no
hostnames, no exception texts (a driver error can quote the DSN), no job
ids or payloads. Failed-job counts are reported, not gated on — one
failed job is an alert for /ops/queues, not an outage.
"""

from datetime import datetime, timezone

from sqlalchemy import create_engine, text

from app.config import settings

# rq's worker key lives worker_ttl (420 s) + 60 s past its last
# heartbeat, and an IDLE worker heartbeats only once per blocking
# dequeue (worker_ttl - 15 s) — anything younger than this is alive
WORKER_HEARTBEAT_MAX_AGE = 480

_probe_engine = None


def _engine():
    """A small dedicated engine with a connect timeout: the app engine
    has none, and a readiness probe that hangs for the TCP timeout is
    as useless as no probe."""
    global _probe_engine
    if _probe_engine is None:
        _probe_engine = create_engine(
            settings.database_url, pool_pre_ping=True, pool_size=1,
            max_overflow=2, pool_timeout=3,
            connect_args={"connect_timeout": 3})
    return _probe_engine


def check_database() -> bool:
    try:
        with _engine().connect() as connection:
            connection.execute(text("select 1"))
        return True
    except Exception:
        return False


def check_redis() -> bool:
    from app.workers.queue import redis_conn
    try:
        return bool(redis_conn.ping())
    except Exception:
        return False


def live_workers(now: datetime | None = None) -> int:
    from rq import Worker

    from app.workers.queue import redis_conn
    now = now or datetime.now(timezone.utc)
    alive = 0
    for worker in Worker.all(connection=redis_conn):
        beat = worker.last_heartbeat
        if beat is None:
            continue
        if beat.tzinfo is None:            # rq stores naive UTC
            beat = beat.replace(tzinfo=timezone.utc)
        if (now - beat).total_seconds() <= WORKER_HEARTBEAT_MAX_AGE:
            alive += 1
    return alive


def failed_counts() -> dict[str, int]:
    from rq.registry import FailedJobRegistry

    from app.workers.queue import STAGES, redis_conn
    return {name: FailedJobRegistry(name, connection=redis_conn).count
            for name in STAGES}


def readiness() -> dict:
    database = check_database()
    redis_ok = check_redis()
    workers: int | None = None
    failed: dict[str, int] | None = None
    if redis_ok:
        try:
            workers = live_workers()
            failed = failed_counts()
        except Exception:
            workers, failed = None, None
    worker_ok = bool(workers)
    checks = {
        "database": "ok" if database else "error",
        "redis": "ok" if redis_ok else "error",
        "worker": ("ok" if worker_ok
                   else "unknown" if workers is None else "none_alive"),
    }
    ready = database and redis_ok and worker_ok
    return {
        "status": "ready" if ready else "not_ready",
        "checks": checks,
        "workers_alive": workers,
        "failed_jobs": failed,
        "failed_total": sum(failed.values()) if failed is not None else None,
    }

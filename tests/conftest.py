"""Test isolation: the suite never writes into the dev/demo database or
the dev Redis.

Tests used to commit rows (inquiries, kpi snapshots, llm_call rows) and
schedule RQ jobs into the same database and Redis the demo runs on. This
module runs before any test module imports app.db / app.workers.queue and
re-points both:

- DATABASE_URL -> <configured db>_test (or TEST_DATABASE_NAME), created
  on first use, migrated to head and seeded once per session, exactly
  like CI's migrate+seed steps.
- REDIS_URL -> db index TEST_REDIS_DB (default 15), flushed per session.

Parallel suites (e.g. several worktrees) set distinct TEST_DATABASE_NAME
and TEST_REDIS_DB values. When no database is reachable the URL is still
re-pointed and the DB-backed tests skip as before.
"""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.config import settings

_base = make_url(settings.database_url)
_test_name = os.environ.get("TEST_DATABASE_NAME") or f"{_base.database}_test"
if _base.database == _test_name:
    raise RuntimeError("test database name equals the configured database")
_test_url = _base.set(database=_test_name).render_as_string(hide_password=False)

_redis_db = int(os.environ.get("TEST_REDIS_DB", "15"))
_redis_url = settings.redis_url.split("?")[0].rstrip("/")
_redis_root = _redis_url.rsplit("/", 1)[0] if _redis_url.count("/") > 2 else _redis_url
_test_redis_url = f"{_redis_root}/{_redis_db}"

settings.database_url = _test_url
settings.redis_url = _test_redis_url
# the box's own mail routing never decides what a test sees: a demo box
# (MAIL_SINK_DIR=outbox in its .env) silently sank every mail the SMTP
# fakes were waiting for. Tests that need the sink or shadow mode set it.
settings.mail_sink_dir = ""
settings.mail_sink_from = ""
settings.shadow_mode = False
os.environ["DATABASE_URL"] = _test_url     # subprocesses (CLI tests)
os.environ["REDIS_URL"] = _test_redis_url


def _prepare_database() -> None:
    admin = create_engine(
        _base.set(database="postgres"), isolation_level="AUTOCOMMIT",
        pool_pre_ping=True, connect_args={"connect_timeout": 3})
    try:
        with admin.connect() as c:
            exists = c.execute(
                text("select 1 from pg_database where datname = :n"),
                {"n": _test_name}).scalar()
            if not exists:
                c.execute(text(f'create database "{_test_name}"'))
    except Exception:
        return                      # no database: DB tests skip themselves
    finally:
        admin.dispose()

    from alembic import command
    from alembic.config import Config

    # file-less Config: alembic.ini's logging section would otherwise run
    # fileConfig() mid-session and disable the loggers tests assert on
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = Config()
    cfg.set_main_option("script_location", os.path.join(here, "migrations"))
    command.upgrade(cfg, "head")

    from scripts.seed import seed
    seed()


def _prepare_redis() -> None:
    try:
        from redis import Redis
        conn = Redis.from_url(_test_redis_url, socket_connect_timeout=2,
                              socket_timeout=2)
        conn.flushdb()
    except Exception:
        pass


def pytest_sessionstart(session):
    _prepare_database()
    _prepare_redis()


@pytest.fixture(autouse=True)
def _no_local_company_profile(monkeypatch, tmp_path_factory):
    """config/company_profile.json is the box's own file (the demo's
    `scripts.demo tender` writes one): every test sees an ABSENT profile
    unless it sets one itself — a local profile must not decide what a
    go/no-go or package test asserts."""
    import app.tenders.profile as profile
    monkeypatch.setattr(profile, "PROFILE_PATH",
                        tmp_path_factory.getbasetemp()
                        / "no_company_profile.json")

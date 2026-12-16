"""Ops foundation pins (2026-09-25): verified backups (the Git-Bash
empty-archive drill), remote retention that can never delete the last
good copy, one idempotent chain entrypoint, /health/ready, dormant-by-
default Sentry with an e-mail scrubber, loopback-only Uptime Kuma, and
the .env.example drift guard.

Shell pieces are tested by running the functions LIFTED OUT OF the real
scripts (not copies) under bash; skipped where no bash exists. Redis-
and DB-backed tests skip without a reachable service."""

import gzip
import io
import pathlib
import shutil
import subprocess
import tarfile
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings, settings
from scripts import backup_retention as retention

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="no bash available")


def _script(name: str) -> str:
    return (ROOT / "scripts" / name).read_text(encoding="utf-8")


def _lift(source: str, start: str, end: str) -> str:
    """The block of a script from `start` up to (not incl.) `end`."""
    return source[source.index(start):source.index(end, source.index(start))]


def _bash(tmp_path, script: str, env: dict | None = None):
    # LF only: bash chokes on CRLF ("set: pipefail: invalid option")
    (tmp_path / "probe.sh").write_text(
        "set -euo pipefail\n" + script, encoding="utf-8", newline="\n")
    import os
    full_env = dict(os.environ)
    full_env.update(env or {})
    return subprocess.run([BASH, "probe.sh"], cwd=tmp_path,
                          capture_output=True, text=True, env=full_env,
                          encoding="utf-8", errors="replace")


def _redis_ok() -> bool:
    try:
        from app.workers.queue import redis_conn
        return bool(redis_conn.ping())
    except Exception:
        return False


def _db_ok() -> bool:
    try:
        from app.db import engine
        with engine.connect() as c:
            c.execute(text("select 1"))
        return True
    except Exception:
        return False


REDIS = _redis_ok()
DB = _db_ok()
needs_redis = pytest.mark.skipif(not REDIS, reason="no redis reachable")


# ------------------------------------------------------------ A1 backups

def test_scripts_disable_git_bash_path_conversion_before_any_docker_call():
    """Git Bash turned `-C /data` into 'C:/Program Files/Git/data' on
    its way to docker: the 2026-08-09 drill's rawstore archive was 20
    bytes with 0 entries. The export must precede every docker call."""
    for name in ("backup.sh", "restore.sh", "deploy.sh"):
        source = _script(name)
        assert "export MSYS_NO_PATHCONV=1" in source, name
        assert "export MSYS2_ARG_CONV_EXCL='*'" in source, name
        first_docker = source.index("docker compose")
        assert source.index("export MSYS_NO_PATHCONV=1") < first_docker


def _tar_gz(path: pathlib.Path, members: dict[str, bytes | None]):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    path.write_bytes(buffer.getvalue())


def _backup_verifiers() -> str:
    return _lift(_script("backup.sh"), "fail() {", "source_files() {")


@needs_bash
def test_backup_refuses_an_empty_archive(tmp_path):
    (tmp_path / "empty.tar.gz").write_bytes(gzip.compress(b""))  # the bug
    _tar_gz(tmp_path / "dir-only.tar.gz", {"raw/": None})
    _tar_gz(tmp_path / "full.tar.gz", {"raw/": None, "raw/a.json": b"{}",
                                       "raw/b.xml": b"<x/>"})
    lifted = _backup_verifiers()

    empty = _bash(tmp_path, lifted + 'verify_tar empty.tar.gz 0\n')
    assert empty.returncode != 0
    assert "LEER" in empty.stderr

    # the source HAD files, the archive has none: never a good copy
    hollow = _bash(tmp_path, lifted + 'verify_tar dir-only.tar.gz 5\n')
    assert hollow.returncode != 0

    # a genuinely empty directory (fresh box) is a correct copy
    fresh = _bash(tmp_path, lifted + 'verify_tar dir-only.tar.gz 0\n')
    assert fresh.returncode == 0, fresh.stderr

    good = _bash(tmp_path, lifted + 'verify_tar full.tar.gz 2\n')
    assert good.returncode == 0, good.stderr
    assert "3 Einträge, 2 Dateien" in good.stdout

    # files vanished while tar ran (redaction scrub): warn, keep the copy
    fewer = _bash(tmp_path, lifted + 'verify_tar full.tar.gz 3\n')
    assert fewer.returncode == 0
    assert "WARNUNG" in fewer.stdout


@needs_bash
def test_backup_dir_survives_files_changing_while_tar_runs(tmp_path):
    """GNU tar exits 1 when a file is added to or removed from a
    directory it is archiving (measured in the api image, tar 1.35) —
    routine on a live raw store. backup_dir failed on ANY non-zero exit,
    so a mail arriving during the nightly tar aborted the run before the
    off-site copy and the dead-man ping; verify_tar's 'fewer files =
    warning' was unreachable. Status 1 now warns and lets verify_tar
    decide; 2+ (and an unreadable archive) still fail."""
    _tar_gz(tmp_path / "full.tar.gz", {"raw/": None, "raw/a.json": b"{}",
                                       "raw/b.xml": b"<x/>"})
    (tmp_path / "backups").mkdir()
    shim = """
fake_compose() {
    shift 3                       # exec -T api
    if [ "$1" = sh ]; then echo "$SOURCE_FILES"; return 0; fi
    [ -n "$ARCHIVE" ] && cat "$ARCHIVE"
    return "$TAR_STATUS"
}
COMPOSE=fake_compose
BACKUP_DIR=backups LABEL=nightly STAMP=20260927-0210
"""
    lifted = _lift(_script("backup.sh"), "fail() {",
                   "# the retention decision")
    body = lifted + shim + "backup_dir /data raw rawstore\necho WEITER\n"
    final = tmp_path / "backups" / "rawstore-nightly-20260927-0210.tar.gz"

    def run(status, files, archive="full.tar.gz"):
        for leftover in (tmp_path / "backups").iterdir():
            leftover.unlink()
        return _bash(tmp_path, body, env={
            "TAR_STATUS": str(status), "SOURCE_FILES": str(files),
            "ARCHIVE": archive})

    changed = run(1, 2)                   # a file added mid-archive
    assert changed.returncode == 0, changed.stderr
    assert "tar-Status 1" in changed.stdout
    assert "WEITER" in changed.stdout and final.exists()

    removed = run(1, 3)                   # one vanished mid-archive
    assert removed.returncode == 0, removed.stderr
    assert "WARNUNG: 2 von 3 Dateien" in removed.stdout
    assert "WEITER" in removed.stdout and final.exists()

    clean = run(0, 2)
    assert clean.returncode == 0 and "tar-Status" not in clean.stdout

    fatal = run(2, 2)
    assert fatal.returncode != 0 and "Status 2" in fatal.stderr
    assert "WEITER" not in fatal.stdout and not final.exists()

    # status 1 with nothing usable written: verify_tar still refuses it
    hollow = run(1, 2, archive="")
    assert hollow.returncode != 0 and not final.exists()


@needs_bash
def test_backup_refuses_a_truncated_or_tableless_dump(tmp_path):
    body = "SET statement_timeout = 0;\nCREATE TABLE public.inquiry (id uuid);\n"
    footer = "--\n-- PostgreSQL database dump complete\n--\n"
    (tmp_path / "good.sql.gz").write_bytes(gzip.compress((body + footer).encode()))
    (tmp_path / "cut.sql.gz").write_bytes(gzip.compress(body.encode()))
    (tmp_path / "hollow.sql.gz").write_bytes(
        gzip.compress(("SET x = 0;\n" + footer).encode()))
    (tmp_path / "junk.sql.gz").write_bytes(b"not gzip at all")
    lifted = _backup_verifiers()

    assert _bash(tmp_path, lifted + "verify_dump good.sql.gz\n").returncode == 0
    for bad in ("cut", "hollow", "junk"):
        run = _bash(tmp_path, lifted + f"verify_dump {bad}.sql.gz\n")
        assert run.returncode != 0, bad
        assert "FEHLER" in run.stderr, bad


@needs_bash
def test_backup_exported_variable_wins_over_env_file(tmp_path):
    """A drill points BACKUP_DIR at a scratch dir without editing .env —
    the literal .env reader must not overwrite an exported value."""
    source = _script("backup.sh")
    start = source.index("if [ -f .env ]; then")
    reader = source[start:source.index("fi", source.index("done < .env")) + 2]
    (tmp_path / ".env").write_text(
        "BACKUP_DIR=/from/env\nBACKUP_REMOTE=host:path/\n",
        encoding="utf-8", newline="\n")
    run = _bash(tmp_path, reader + '\nprintf "%s|%s" "$BACKUP_DIR" '
                '"$BACKUP_REMOTE"\n', env={"BACKUP_DIR": "/scratch/drill",
                                           "BACKUP_REMOTE": ""})
    assert run.returncode == 0, run.stderr
    assert run.stdout == "/scratch/drill|host:path/"


def test_backup_ships_additively_and_verifies_before_it_counts():
    source = _script("backup.sh")
    code = "\n".join(line for line in source.splitlines()
                     if not line.strip().startswith("#"))
    assert "--delete" not in code          # never mirror-delete remotely
    assert "-mtime" not in code            # the old blind local prune
    # verification happens BEFORE the rename that makes an archive real
    assert code.index('verify_dump "$TMP"') < code.index(
        'mv "$TMP" "$BACKUP_DIR/db-')
    assert code.index('verify_tar "$tmp"') < code.index('mv "$tmp" "$final"')
    # remote prune only after shipping, decided from the REMOTE listing
    assert code.index("rsync -a") < code.index("rsync --list-only")


@needs_bash
def test_backup_remote_home_never_becomes_the_filesystem_root(tmp_path):
    source = _script("backup.sh")
    start = source.index('case "$BACKUP_REMOTE" in')
    block = source[start:source.index("esac", start) + 4]
    for given, expected in (("u1@box.example:", "u1@box.example:"),
                            ("u1@box.example:backups", "u1@box.example:backups/"),
                            ("u1@box.example:backups/", "u1@box.example:backups/"),
                            ("/mnt/nas/backups", "/mnt/nas/backups/")):
        run = _bash(tmp_path, f"BACKUP_REMOTE='{given}'\n" + block
                    + '\nprintf "%s" "$REMOTE"\n')
        assert run.stdout == expected, given


@needs_bash
@pytest.mark.skipif(shutil.which("rsync") is None, reason="no rsync")
def test_backup_remote_ships_then_prunes_without_losing_good_copies(tmp_path):
    """The whole remote section of backup.sh against a mounted-path
    remote: new archives are shipped, old ones pruned only because
    enough newer good ones arrived, foreign files untouched."""
    import sys
    source = _script("backup.sh")
    functions = (_lift(source, "fail() {", "# pg_dump writes the")
                 + _lift(source, "retention() {", 'echo "== DB dump"'))
    remote_block = _lift(source, 'if [ -n "${BACKUP_REMOTE:-}" ]; then',
                         'echo "== Aufbewahrung lokal')
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "backup_retention.py",
                tmp_path / "scripts" / "backup_retention.py")
    local, remote = tmp_path / "local", tmp_path / "remote"
    local.mkdir()
    remote.mkdir()
    now = datetime.now(timezone.utc)

    def name(days):
        stamp = (now - timedelta(days=days)).strftime("%Y%m%d-%H%M%SZ")
        return f"db-nightly-{stamp}.sql.gz"

    for days in range(8):
        (local / name(days)).write_bytes(b"x" * 2000)
    (local / ".db-nightly-20990101-000000Z.sql.gz.tmp").write_bytes(b"x")
    for days in (40, 41):
        (remote / name(days)).write_bytes(b"x" * 2000)
    (remote / "README.txt").write_text("foreign")

    script = (functions + remote_block).replace("\r\n", "\n")
    run = _bash(tmp_path, script, env={
        "BACKUP_DIR": str(local.as_posix()), "BACKUP_REMOTE": str(remote.as_posix()),
        "BACKUP_PYTHON": sys.executable, "KEEP_DAYS": "30", "MIN_KEEP": "7",
        "COMPOSE": "false"})
    assert run.returncode == 0, run.stderr
    shipped = {p.name for p in remote.iterdir()}
    assert {name(d) for d in range(8)} <= shipped
    assert name(40) not in shipped and name(41) not in shipped
    assert "README.txt" in shipped
    assert not any(n.endswith(".tmp") for n in shipped)


def _restore_check() -> str:
    source = _script("restore.sh")
    return (_lift(source, "fail() {", "# fail CLOSED on the mode")
            + _lift(source, "check_dump() {", "table_counts() {"))


@needs_bash
def test_restore_refuses_a_dump_that_switches_databases(tmp_path):
    """A pg_dumpall / `pg_dump -C` dump carries \\connect: fed to the
    DRILL it would continue writing into the live supplier_os."""
    footer = "-- PostgreSQL database dump complete\n"
    table = "CREATE TABLE public.x (id int);\n"
    (tmp_path / "switch.sql.gz").write_bytes(gzip.compress(
        (table + "\\connect supplier_os\n" + table + footer).encode()))
    (tmp_path / "create.sql.gz").write_bytes(gzip.compress(
        ("CREATE DATABASE supplier_os WITH TEMPLATE = template0;\n"
         + footer).encode()))
    (tmp_path / "plain.sql.gz").write_bytes(
        gzip.compress((table + footer).encode()))
    (tmp_path / "cut.sql.gz").write_bytes(gzip.compress(table.encode()))
    lifted = _restore_check()

    for bad in ("switch", "create", "cut"):
        run = _bash(tmp_path, f'DUMP={bad}.sql.gz\n' + lifted + "check_dump\n")
        assert run.returncode != 0, bad
    ok = _bash(tmp_path, "DUMP=plain.sql.gz\n" + lifted + "check_dump\n")
    assert ok.returncode == 0, ok.stderr


def test_restore_drill_never_writes_to_the_live_side():
    source = _script("restore.sh")
    assert 'DRILL_DB="supplier_os_drill"' in source
    drill = _lift(source, 'if [ "$MODE" = "--drill" ]; then', "\nelse\n")
    # every DROP/CREATE and the restore itself target the scratch DB
    for line in drill.splitlines():
        if "DROP DATABASE" in line or "CREATE DATABASE" in line:
            assert "$DRILL_DB" in line, line
    assert '-v ON_ERROR_STOP=1 -d "$DRILL_DB"' in drill
    # the live DB only ever sees the SELECT-only count helper
    assert "-d supplier_os" not in drill
    assert "table_counts supplier_os" in drill
    counts = _lift(source, "table_counts() {", "check_dump\n\nif")
    assert "SELECT" in counts
    for verb in ("INSERT", "UPDATE", "DELETE", "DROP", "CREATE", "TRUNCATE",
                 "ALTER"):
        assert verb not in counts.upper(), verb
    # archives are listed on the host, never extracted into /data/raw
    assert "tar -tzf" in drill and "tar xzf" not in drill
    # the scratch DB goes on ANY exit
    assert "trap" in drill and "DROP DATABASE IF EXISTS $DRILL_DB" in drill
    # and the dump is checked before anything is dropped, in both modes
    assert source.index("\ncheck_dump\n") < source.index('-c "DROP DATABASE')


@needs_bash
def test_restore_refuses_an_unknown_mode_before_anything_else(tmp_path):
    """'--dril' used to fall through to the REAL restore branch."""
    import os
    run = subprocess.run(
        [BASH, str(ROOT / "scripts" / "restore.sh"), "missing.sql.gz",
         "--dril"], cwd=tmp_path, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
        env={**os.environ, "PATH": os.environ.get("PATH", "")})
    assert run.returncode != 0
    assert "unbekannter Modus" in run.stderr
    source = _script("restore.sh")
    # before docker is even asked anything
    assert source.index('*) fail "unbekannter Modus') < source.index(
        "docker compose")


# ------------------------------------------------------ A2 retention

NOW = datetime(2026, 9, 25, 2, 10, tzinfo=timezone.utc)


def _name(kind: str, days_ago: float, label: str = "nightly") -> str:
    stamp = (NOW - timedelta(days=days_ago)).strftime("%Y%m%d-%H%M%SZ")
    suffix = ".sql.gz" if kind == "db" else ".tar.gz"
    return f"{kind}-{label}-{stamp}{suffix}"


def _archives(kind: str, ages, size: int = 50_000):
    return [retention.parse_name(_name(kind, age), size) for age in ages]


def test_retention_keeps_the_window_and_prunes_what_is_older():
    archives = _archives("db", range(40))          # 40 nightlies
    doomed = retention.to_delete(archives, NOW)
    assert doomed == sorted(_name("db", age) for age in range(31, 40))


def test_retention_never_deletes_the_last_good_copies():
    """A month of failing backups: everything left is older than 30
    days. The naive prune deleted all of it; the guard keeps the newest
    min_keep of each kind."""
    archives = _archives("rawstore", range(45, 60))
    doomed = retention.to_delete(archives, NOW, keep_days=30, min_keep=7)
    kept = {a.name for a in archives} - set(doomed)
    assert kept == {_name("rawstore", age) for age in range(45, 52)}
    # and with fewer archives than min_keep nothing goes at all
    assert retention.to_delete(_archives("db", [90, 120]), NOW) == []


def test_retention_does_not_count_hollow_archives_as_good_copies():
    """The 20-byte empty gzips of the Git-Bash bug must never satisfy
    the min-keep guard for an older, real archive."""
    hollow = _archives("rawstore", range(10), size=20)
    real_old = _archives("rawstore", [40, 41])
    doomed = retention.to_delete(hollow + real_old, NOW, min_keep=3)
    assert not set(doomed) & {a.name for a in real_old}


def test_retention_guards_each_kind_separately():
    db_fresh = _archives("db", range(10))
    evidence_old = _archives("evidence", [50, 51])
    doomed = retention.to_delete(db_fresh + evidence_old, NOW, min_keep=3)
    assert not set(doomed) & {a.name for a in evidence_old}


def test_retention_only_ever_touches_names_backup_sh_writes():
    listing = "\n".join([
        f"2000000 {_name('db', 90)}",                  # real, old
        "2000000 notes-20200101-000000Z.sql.gz",       # foreign kind
        "2000000 db-nightly-20200101-000000Z.tar.gz",  # kind/suffix clash
        "2000000 .db-nightly-20200101-000000Z.sql.gz.tmp",
        "2000000 db-../../etc-20200101-000000Z.sql.gz",
        "2000000 db-nightly-20201341-000000Z.sql.gz",  # impossible date
    ] + [f"2000000 {_name('db', age)}" for age in range(8)])
    archives = retention.parse_listing(listing, "plain")
    assert {a.name for a in archives} == (
        {_name("db", 90)} | {_name("db", age) for age in range(8)})
    assert retention.to_delete(archives, NOW) == [_name("db", 90)]


def test_retention_parses_rsync_list_only_output():
    listing = "\n".join([
        "drwxr-xr-x          4,096 2026/09/25 02:10:05 .",
        f"-rw-r--r--      1,812,669 2026/09/25 02:10:05 {_name('db', 0)}",
        f"-rw-r--r--             20 2026/08/09 02:10:05 {_name('rawstore', 47)}",
        f"lrwxrwxrwx             10 2026/08/09 02:10:05 {_name('db', 60)}",
        "garbage line",
    ])
    archives = retention.parse_listing(listing, "rsync")
    by_name = {a.name: a for a in archives}
    assert by_name[_name("db", 0)].size == 1_812_669
    assert by_name[_name("rawstore", 47)].good is False
    assert _name("db", 60) not in by_name          # symlinks are skipped


def test_retention_reads_legacy_local_time_names():
    legacy = retention.parse_name("db-nightly-20260801-021000.sql.gz", 5000)
    assert legacy is not None
    assert legacy.stamp == datetime(2026, 8, 1, 2, 10, tzinfo=timezone.utc)


def test_retention_refuses_unsafe_parameters():
    with pytest.raises(ValueError):
        retention.to_delete([], NOW, min_keep=0)
    with pytest.raises(ValueError):
        retention.to_delete([], NOW.replace(tzinfo=None))


def test_retention_cli_prints_names_to_delete(tmp_path):
    import sys
    listing = "\n".join(f"50000 {_name('db', age)}" for age in range(35))
    run = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "backup_retention.py"),
         "--format", "plain", "--now", NOW.isoformat()],
        input=listing, capture_output=True, text=True, encoding="utf-8")
    assert run.returncode == 0, run.stderr
    assert run.stdout.split() == sorted(
        _name("db", age) for age in range(31, 35))
    assert "db: 35 Archive" in run.stderr


# ----------------------------------------------------------- A3 chains

def _clean_chain_queues():
    from rq import Queue
    from rq.registry import ScheduledJobRegistry, StartedJobRegistry

    from app.workers.queue import redis_conn
    from scripts.start_chains import LOCK_NAME
    for name in ("intake", "followup", "tenders"):
        Queue(name, connection=redis_conn).empty()
        for registry_class in (ScheduledJobRegistry, StartedJobRegistry):
            registry = registry_class(name, connection=redis_conn)
            for job_id in registry.get_job_ids():
                redis_conn.zrem(registry.key, job_id)
    redis_conn.delete(LOCK_NAME)


def _chain_jobs(suffix: str) -> int:
    from rq import Queue
    from rq.job import Job
    from rq.registry import ScheduledJobRegistry, StartedJobRegistry

    from app.workers.queue import redis_conn
    ids = []
    for name in ("intake", "followup", "tenders"):
        ids += Queue(name, connection=redis_conn).get_job_ids()
        ids += ScheduledJobRegistry(name, connection=redis_conn).get_job_ids()
        ids += StartedJobRegistry(name, connection=redis_conn).get_job_ids()
    return sum(1 for job in Job.fetch_many(ids, connection=redis_conn)
               if job and (job.func_name or "").endswith("." + suffix))


@pytest.fixture()
def clean_chains(monkeypatch):
    monkeypatch.setattr(settings, "imap_host", "imap.example.com")
    monkeypatch.setattr(settings, "tender_sources", "ted")
    _clean_chain_queues()
    yield
    _clean_chain_queues()


@needs_redis
def test_start_chains_twice_arms_each_chain_exactly_once(clean_chains):
    """The worker container runs this on EVERY start and deploy.sh runs
    it right after: no amount of repetition may multiply a chain."""
    from scripts import start_chains

    first = start_chains.run()
    assert {state for _, state, _ in first} == {"armed"}
    second = start_chains.run()
    assert {state for _, state, _ in second} == {"already-armed"}
    start_chains.run()
    for chain in start_chains.CHAINS:
        assert _chain_jobs(chain.func_name) == 1, chain.name


@needs_redis
def test_start_chains_sees_scheduled_and_running_chains(clean_chains):
    from rq import Worker
    from rq.job import Job
    from rq.registry import StartedJobRegistry

    from app.workers.queue import enqueue_at, redis_conn
    from scripts import start_chains

    # the weekly chain re-armed itself: scheduled next week
    enqueue_at("followup", datetime.now(timezone.utc) + timedelta(days=7),
               "app.workers.followup.kpi_snapshot_job")
    # the tender chain is executing right now, on a live worker
    worker = Worker(["intake"], connection=redis_conn)
    worker.register_birth()
    try:
        job = Job.create("app.workers.tenders.tender_poll_job",
                         connection=redis_conn)
        job.worker_name = worker.name
        job.save()
        StartedJobRegistry("tenders", connection=redis_conn).add(job,
                                                                 ttl=600)

        states = {name: state for name, state, _ in start_chains.run()}
    finally:
        worker.register_death()
    assert states["kpi_snapshot"] == "already-armed"
    assert states["tender_radar"] == "already-armed"
    assert states["redaction"] == "armed"
    assert _chain_jobs("kpi_snapshot_job") == 1
    assert _chain_jobs("tender_poll_job") == 1


@needs_redis
def test_start_chains_leaves_dormant_chains_alone(clean_chains, monkeypatch,
                                                  capsys):
    from scripts import start_chains

    monkeypatch.setattr(settings, "imap_host", "")
    monkeypatch.setattr(settings, "tender_sources", "")
    states = {name: state for name, state, _ in start_chains.run()}
    assert states == {"intake": "dormant", "kpi_snapshot": "armed",
                      "redaction": "armed", "tender_radar": "dormant",
                      "kpi_monthly": "armed"}
    assert _chain_jobs("poll_intake") == 0
    assert _chain_jobs("tender_poll_job") == 0
    # asked for BY NAME while dormant: a failed request, not a no-op
    assert start_chains.main(["tender_radar"]) == 1
    assert "TENDER_SOURCES" in capsys.readouterr().out
    # --status reports without arming anything
    _clean_chain_queues()
    assert start_chains.main(["--status"]) == 0
    assert "missing" in capsys.readouterr().out
    assert _chain_jobs("kpi_snapshot_job") == 0


@needs_redis
def test_starters_schedule_the_monthly_report_and_run_the_radar(
        clean_chains):
    """Chains with their own starter: the monthly KPI report is SCHEDULED
    for the next 1st 06:00 Vienna (never run on arming — it would
    snapshot on every deploy), the radar goes through
    app.workers.tenders.start_chain (enqueued now, its timeout kept)."""
    from rq import Queue
    from rq.job import Job
    from rq.registry import ScheduledJobRegistry

    from app.workers.kpi import next_monthly_run
    from app.workers.queue import redis_conn
    from scripts import start_chains

    states = {name: (state, detail)
              for name, state, detail in start_chains.run(
                  ["kpi_monthly", "tender_radar"])}
    assert states["kpi_monthly"][0] == "armed"
    assert states["tender_radar"][0] == "armed"
    followup_now = Queue("followup", connection=redis_conn).get_job_ids()
    scheduled = ScheduledJobRegistry("followup", connection=redis_conn)
    monthly = [job for job in Job.fetch_many(scheduled.get_job_ids(),
                                             connection=redis_conn)
               if job and job.func_name.endswith(".kpi_monthly_job")]
    assert len(monthly) == 1 and monthly[0].id not in followup_now
    at = scheduled.get_scheduled_time(monthly[0])
    assert abs((at - next_monthly_run()).total_seconds()) < 5
    radar = [job for job in Job.fetch_many(
        Queue("tenders", connection=redis_conn).get_job_ids(),
        connection=redis_conn)
        if job and job.func_name.endswith(".tender_poll_job")]
    assert len(radar) == 1 and radar[0].timeout == 3600
    # a second start is a no-op for both
    again = {name: state for name, state, _ in start_chains.run(
        ["kpi_monthly", "tender_radar"])}
    assert again == {"kpi_monthly": "already-armed",
                     "tender_radar": "already-armed"}
    assert _chain_jobs("kpi_monthly_job") == 1
    assert _chain_jobs("tender_poll_job") == 1


@needs_redis
def test_start_chains_contains_a_failing_chain(clean_chains):
    from scripts.start_chains import Chain, run

    def broken() -> bool:
        raise RuntimeError("config exploded")

    chains = [Chain("broken", "followup", "app.workers.followup.nothing",
                    configured=broken),
              Chain("kpi_snapshot", "followup",
                    "app.workers.followup.kpi_snapshot_job")]
    results = {name: state for name, state, _ in run(chains=chains)}
    assert results == {"broken": "error", "kpi_snapshot": "armed"}


@needs_redis
def test_start_chains_refuses_a_database_behind_the_code(clean_chains,
                                                         monkeypatch,
                                                         capsys):
    """The worker container arms chains BEFORE the deploy/start script
    migrates: an immediately-run chain hit the old schema and lost its
    batch. Behind the head nothing is armed, --status still reports."""
    from scripts import start_chains
    monkeypatch.setattr(start_chains, "schema_state",
                        lambda: ("a2c4e6f81b37", "2d472a59d7f4"))
    assert start_chains.main([]) == 1
    assert "nicht auf dem Stand des Codes" in capsys.readouterr().err
    assert _chain_jobs("kpi_snapshot_job") == 0
    assert _chain_jobs("redaction_job") == 0
    assert start_chains.main(["--status"]) == 0


def test_schema_state_reads_the_database_and_the_code_head():
    from scripts.start_chains import schema_state
    try:
        current, head = schema_state()
    except Exception:
        pytest.skip("no database reachable")
    assert head and current == head     # the test DB is migrated to head


def test_every_registered_chain_resolves_to_a_self_arming_job():
    import inspect

    from rq.utils import import_attribute

    from scripts.start_chains import CHAINS
    assert {c.name for c in CHAINS} >= {"intake", "kpi_snapshot",
                                        "redaction", "tender_radar",
                                        "kpi_monthly"}
    for chain in CHAINS:
        func = import_attribute(chain.func)
        module = inspect.getsource(inspect.getmodule(func))
        # the job re-arms itself behind a scheduled-registry guard
        assert "already_armed" in module, chain.name
        from app.workers.queue import STAGES
        assert chain.queue in STAGES
        if chain.starter:
            # a custom starter lives next to its job and guards too
            starter = import_attribute(chain.starter)
            assert inspect.getmodule(starter) is inspect.getmodule(func)
    starters = {c.name: c.starter for c in CHAINS}
    assert starters["tender_radar"] == "app.workers.tenders.start_chain"
    assert starters["kpi_monthly"] == "app.workers.kpi.arm_kpi_monthly_chain"


def test_radar_never_shares_a_worker_with_the_pipeline():
    """On the one shared worker the radar's hour-long daily run held an
    approved clarification mail in the queue for its whole duration
    (first live start on the demo box). The radar has its own queue and
    worker; the pipeline worker never listens on it."""
    from app.workers.tenders import CHAIN_QUEUE
    from scripts.start_chains import CHAINS
    base = yaml.safe_load((ROOT / "docker-compose.yml").read_text(
        encoding="utf-8"))
    pipeline = base["services"]["worker"]["command"].split()
    radar = base["services"]["worker-tenders"]["command"].split()
    assert CHAIN_QUEUE == "tenders"
    assert "tenders" not in pipeline and radar[-1] == "tenders"
    assert "--with-scheduler" in radar       # moves the next-day re-arm
    assert "scripts.start_chains" not in " ".join(radar)
    assert {c.name: c.queue for c in CHAINS}["tender_radar"] == "tenders"
    dev = yaml.safe_load((ROOT / "docker-compose.override.yml").read_text(
        encoding="utf-8"))
    assert dev["services"]["worker-tenders"]["volumes"] == \
        dev["services"]["worker"]["volumes"]


def test_worker_container_arms_chains_before_it_starts_working():
    base = yaml.safe_load((ROOT / "docker-compose.yml").read_text(
        encoding="utf-8"))
    command = base["services"]["worker"]["command"]
    assert command.index("scripts.start_chains") < command.index("rq worker")
    # a failing start_chains must never keep the worker down
    assert "|| echo" in command and "exec rq worker" in command
    assert "-c app.workers.rq_config" in command
    assert "--with-scheduler" in command
    for service in ("api", "worker"):
        env = base["services"][service]["environment"]
        assert env["REDIS_URL"] == "redis://redis:6379"
        assert env["RAW_STORE_PATH"] == "/data/raw"


def test_single_chain_starters_go_through_the_guarded_entrypoint():
    for script, name in (("start_intake.py", "intake"),
                         ("start_kpi_chain.py", "kpi_snapshot"),
                         ("start_redaction_chain.py", "redaction"),
                         ("start_tender_radar.py", "tender_radar")):
        source = _script(script)
        assert f'main(["{name}"])' in source, script
        assert "enqueue(" not in source, script


def test_deploy_arms_chains_after_the_stack_is_up_and_checks_readiness():
    source = _script("deploy.sh")
    up = source.index("up -d --remove-orphans")
    assert up < source.index("python -m scripts.start_chains")
    assert up < source.index("from app.health import readiness")


def test_deploy_judges_the_compose_files_that_go_live():
    """The hardening assertion ran BEFORE `git reset`, i.e. on the old
    checkout — a bad port in the update went live unjudged. Now the
    update hands over to the NEW deploy.sh, which asserts, then builds."""
    source = _script("deploy.sh")
    reset = source.index("git reset --hard origin/main")
    handover = source.index("exec bash ./scripts/deploy.sh --after-update")
    assertion = source.index('echo "== Härtungs-Assertion')
    assert source.index("bash ./scripts/backup.sh pre-deploy") < reset
    assert reset < handover < assertion < source.index("$COMPOSE build")
    code = "\n".join(line for line in source.splitlines()
                     if not line.strip().startswith("#"))
    assert 'echo "$RENDERED" | grep -q' not in code     # SIGPIPE blind spot


def test_ops_scripts_never_depend_on_an_exec_bit():
    """deploy.sh's `git reset --hard` restores the COMMITTED file mode, so
    an operator's `chmod +x` never survives an update: the handover
    `exec ./scripts/deploy.sh` died with exit 126 on a Linux box, and so
    did the nightly cron and the pre-deploy backup. Every script-to-
    script call goes through `bash`, and the modes are committed 755 as
    well (Windows/MSYS hides a missing bit — shebang files run there)."""
    import re
    for name in ("deploy.sh", "backup.sh", "restore.sh"):
        code = "\n".join(line for line in _script(name).splitlines()
                         if not line.strip().startswith("#"))
        bare = [code[max(0, m.start() - 12):m.end()]
                for m in re.finditer(r"scripts/[a-z_]+\.sh", code)
                if not re.search(r"\bbash (\./)?$", code[:m.start()])]
        assert not bare, (name, bare)
    assert "bash ./scripts/backup.sh nightly" in _cron_block()

    git = shutil.which("git")
    if git is None:
        pytest.skip("no git available")
    listing = subprocess.run(
        [git, "ls-files", "-s", "scripts/deploy.sh", "scripts/backup.sh",
         "scripts/restore.sh"], cwd=ROOT, capture_output=True, text=True)
    if listing.returncode != 0 or not listing.stdout.strip():
        pytest.skip("not a git checkout")
    modes = {line.split("\t")[1]: line.split()[0]
             for line in listing.stdout.strip().splitlines()}
    assert modes == {f"scripts/{n}": "100755"
                     for n in ("deploy.sh", "backup.sh", "restore.sh")}


def test_caddy_caps_the_capture_upload_at_the_app_limit():
    """Starlette spools multipart FILE parts without a size limit and the
    app can only refuse a DECLARED Content-Length, so a chunked upload
    would be spooled in full. The shipped proxy config enforces the
    ceiling on the bytes actually sent — the same number as the app."""
    import re

    from app import capture
    caddy = (ROOT / "Caddyfile").read_text(encoding="utf-8")
    matcher = re.search(r"^\s*@(\w+)\s+path\s+/inquiries/capture\s*$",
                        caddy, re.M)
    assert matcher, "no matcher for /inquiries/capture"
    block = re.search(r"request_body\s+@" + matcher.group(1)
                      + r"\s*\{\s*max_size\s+(\d+)MiB\s*\}", caddy)
    assert block, "no request_body cap on the capture matcher"
    assert int(block.group(1)) * 1024 * 1024 == capture.MAX_CAPTURE_BYTES
    # the cap sits in the site block, before the proxy hands the body on
    assert caddy.index("request_body") < caddy.index("reverse_proxy")


def _cron_block() -> str:
    return _lift(_script("deploy.sh"), 'CRON_MARK="', 'echo "== Bereitschaft')


@needs_bash
def test_deploy_installs_the_backup_cron_idempotently(tmp_path):
    fake_crontab = (
        'crontab() {\n'
        '  if [ "$1" = "-l" ]; then cat cron.txt 2>/dev/null || return 1\n'
        '  else cat > cron.new && mv cron.new cron.txt; fi\n'
        '}\n')
    (tmp_path / "cron.txt").write_text("0 5 * * * /usr/bin/foreign-job\n",
                                       encoding="utf-8", newline="\n")
    script = fake_crontab + _cron_block() + _cron_block()
    run = _bash(tmp_path, script)
    assert run.returncode == 0, run.stderr
    lines = (tmp_path / "cron.txt").read_text(encoding="utf-8").splitlines()
    ours = [line for line in lines if "supplier-os nightly backup" in line]
    assert len(ours) == 1
    assert "bash ./scripts/backup.sh nightly" in ours[0]
    assert "/usr/bin/foreign-job" in lines[0]        # foreign line kept


RENDERED_PORTS = """\
services:
  caddy:
    ports:
      - mode: ingress
        target: 80
        published: "80"
        protocol: tcp
      - mode: ingress
        target: 443
        published: "443"
        protocol: tcp
  uptime-kuma:
    ports:
      - mode: ingress
        host_ip: 127.0.0.1
        target: 3001
        published: "3001"
        protocol: tcp
"""


@needs_bash
def test_deploy_port_assertion_allows_only_80_443_publicly(tmp_path):
    lifted = _lift(_script("deploy.sh"), "public_ports() {",
                   'case "${1:-}" in')
    (tmp_path / "ok.yml").write_text(RENDERED_PORTS, encoding="utf-8",
                                     newline="\n")
    leaky = RENDERED_PORTS.replace("        host_ip: 127.0.0.1\n", "") + (
        "  db:\n    ports:\n      - mode: ingress\n        target: 5432\n"
        '        published: "5433"\n        protocol: tcp\n')
    (tmp_path / "leaky.yml").write_text(leaky, encoding="utf-8",
                                        newline="\n")
    probe = lifted + 'public_ports < "$1" | sort -u | tr "\\n" " "\n'
    (tmp_path / "probe.sh").write_text("set -euo pipefail\n" + probe,
                                       encoding="utf-8", newline="\n")
    ok = subprocess.run([BASH, "probe.sh", "ok.yml"], cwd=tmp_path,
                        capture_output=True, text=True)
    assert ok.stdout == "443 80 "
    leak = subprocess.run([BASH, "probe.sh", "leaky.yml"], cwd=tmp_path,
                          capture_output=True, text=True)
    assert leak.stdout == "3001 443 5433 80 "
    assert 'if [ "$PUBLIC" != "443 80 " ]' in _script("deploy.sh")


def test_deploy_requires_database_url_to_match_db_password():
    source = _script("deploy.sh")
    assert "DATABASE_URL passt nicht zu DB_PASSWORD" in source
    assert "REVIEWER_EMAILS" in source


# ------------------------------------------------------------ A4 health

def _ready_client(monkeypatch, database=True, redis_ok=True, workers=1):
    from app import health
    monkeypatch.setattr(health, "check_database", lambda: database)
    monkeypatch.setattr(health, "check_redis", lambda: redis_ok)
    monkeypatch.setattr(health, "live_workers", lambda now=None: workers)
    monkeypatch.setattr(health, "failed_counts",
                        lambda: {"intake": 0, "parsing": 2})
    from app.main import app
    return TestClient(app)


def test_ready_when_database_redis_and_a_worker_answer(monkeypatch):
    response = _ready_client(monkeypatch).get("/health/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"] == {"database": "ok", "redis": "ok",
                              "worker": "ok"}
    assert body["failed_jobs"] == {"intake": 0, "parsing": 2}
    assert body["failed_total"] == 2       # reported, never gated on


@pytest.mark.parametrize("database,redis_ok,workers,check,state", [
    (False, True, 1, "database", "error"),
    (True, True, 0, "worker", "none_alive"),
    (True, False, 1, "redis", "error"),
])
def test_not_ready_is_a_503(monkeypatch, database, redis_ok, workers,
                            check, state):
    response = _ready_client(monkeypatch, database, redis_ok,
                             workers).get("/health/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["checks"][check] == state
    if not redis_ok:
        assert response.json()["checks"]["worker"] == "unknown"
        assert response.json()["failed_jobs"] is None


def test_ready_is_open_but_leaks_nothing(monkeypatch):
    """Unauthenticated like /health — so a failing driver's message
    (which quotes the DSN) must never reach the body."""
    from app import health
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", "chef@example.com")

    class Exploding:
        def connect(self):
            raise RuntimeError(
                "connection to postgresql://supplier:s3cret@db-host failed")

    monkeypatch.setattr(health, "_engine", lambda: Exploding())
    monkeypatch.setattr(health, "check_redis", lambda: False)
    from app.main import app
    response = TestClient(app).get("/health/ready")
    assert response.status_code == 503           # not 401: no session needed
    assert "s3cret" not in response.text
    assert "db-host" not in response.text
    assert "postgresql" not in response.text


@needs_redis
def test_live_workers_counts_only_recent_heartbeats():
    from rq import Queue, Worker

    from app.health import WORKER_HEARTBEAT_MAX_AGE, live_workers
    from app.workers.queue import redis_conn

    worker = Worker([Queue("intake", connection=redis_conn)],
                    connection=redis_conn, name=f"probe-{uuid.uuid4().hex}")
    worker.register_birth()
    try:
        baseline = live_workers() - 1
        assert live_workers() == baseline + 1
        stale = datetime.now(timezone.utc) - timedelta(
            seconds=WORKER_HEARTBEAT_MAX_AGE + 30)
        redis_conn.hset(worker.key, "last_heartbeat",
                        stale.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
        assert live_workers() == baseline
    finally:
        worker.register_death()


@needs_redis
@pytest.mark.skipif(not DB, reason="no database reachable")
def test_readiness_end_to_end_against_real_services():
    from rq import Queue, Worker

    from app.main import app
    from app.workers.queue import STAGES, redis_conn

    client = TestClient(app)
    worker = Worker([Queue("intake", connection=redis_conn)],
                    connection=redis_conn, name=f"probe-{uuid.uuid4().hex}")
    worker.register_birth()
    try:
        response = client.get("/health/ready")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["workers_alive"] >= 1
        assert set(body["failed_jobs"]) == set(STAGES)
        assert all(isinstance(n, int) for n in body["failed_jobs"].values())
    finally:
        worker.register_death()


# ------------------------------------------------------------ A5 Sentry

def _fake_sentry(monkeypatch, calls: dict):
    """A stand-in module: the real SDK's init would patch Starlette and
    start a transport for the rest of the session (and images built
    before the pin lack it)."""
    import sys
    import types
    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda **kwargs: calls.update(kwargs)
    fake.set_tag = lambda key, value: calls.update({f"tag:{key}": value})
    monkeypatch.setitem(sys.modules, "sentry_sdk", fake)


def test_sentry_stays_dormant_without_a_dsn(monkeypatch):
    from app import observability

    calls: dict = {}
    _fake_sentry(monkeypatch, calls)
    monkeypatch.setattr(settings, "sentry_dsn", "")
    assert observability.init_sentry("api") is False
    assert calls == {}


def test_sentry_init_carries_the_privacy_options(monkeypatch):
    from app import observability

    calls: dict = {}
    _fake_sentry(monkeypatch, calls)
    monkeypatch.setattr(settings, "sentry_dsn",
                        "https://abc@o1.ingest.de.sentry.io/1")
    monkeypatch.setattr(settings, "sentry_environment", "pilot")
    assert observability.init_sentry("worker") is True
    assert calls["send_default_pii"] is False
    assert calls["include_local_variables"] is False
    assert calls["max_request_body_size"] == "never"
    assert calls["before_send"] is observability.scrub_event
    assert calls["before_send_transaction"] is observability.scrub_event
    assert calls["environment"] == "pilot"
    assert "traces_sample_rate" not in calls        # tracing stays off
    assert calls["tag:component"] == "worker"


def test_sentry_options_exist_in_the_pinned_sdk():
    """Every option init_sentry passes is a real parameter of the pinned
    SDK — a renamed option would otherwise surface only on a customer
    box, at the moment it is first configured."""
    import inspect
    sentry_sdk = pytest.importorskip("sentry_sdk")
    from sentry_sdk.consts import ClientConstructor
    accepted = set(inspect.signature(ClientConstructor.__init__).parameters)
    assert {"dsn", "environment", "send_default_pii",
            "include_local_variables", "max_request_body_size",
            "before_send", "before_send_transaction"} <= accepted
    assert sentry_sdk.VERSION.startswith("2.")


def test_scrubber_masks_addresses_everywhere_in_the_event():
    from app.observability import MASK, scrub_event
    event = {
        "exception": {"values": [{
            "type": "SMTPRecipientsRefused",
            "value": "550 rejected: Einkauf.Mueller@kunde-gmbh.de"}]},
        "breadcrumbs": {"values": [
            {"message": "reply from max@example.com merged",
             "data": {"to": ["a.b@example.org", 42]}}]},
        "request": {"url": "https://box/auth/callback?token=eyJabc.def",
                    "query_string": "email=chef%40example.com&x=1"},
        "extra": {"chef@example.com": "key was an address"},
        "level": "error",
        "timestamp": 1727222400.5,
    }
    scrubbed = scrub_event(event, {})
    flat = repr(scrubbed)
    for leaked in ("Einkauf.Mueller", "kunde-gmbh.de", "max@example.com",
                   "a.b@example.org", "chef%40example.com", "eyJabc",
                   "chef@example.com"):
        assert leaked not in flat, leaked
    assert MASK in scrubbed["exception"]["values"][0]["value"]
    assert scrubbed["exception"]["values"][0]["value"].startswith(
        "550 rejected: ")
    assert scrubbed["breadcrumbs"]["values"][0]["data"]["to"][1] == 42
    assert scrubbed["request"]["query_string"].endswith("&x=1")
    assert scrubbed["level"] == "error"
    assert scrubbed["timestamp"] == 1727222400.5


def test_rq_config_module_hands_rq_no_settings():
    """rq reads every UPPERCASE name of the -c module as a setting; a
    SENTRY_DSN there would re-init Sentry with rq's defaults (PII on)."""
    from rq.cli.helpers import read_config_file
    assert read_config_file("app.workers.rq_config") == {}


# ------------------------------------------------------- A6 monitoring

def test_uptime_kuma_is_opt_in_and_loopback_only():
    prod = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text(
        encoding="utf-8"))
    kuma = prod["services"]["uptime-kuma"]
    assert kuma["profiles"] == ["monitoring"]
    assert kuma["ports"] and all(str(p).startswith("127.0.0.1:")
                                 for p in kuma["ports"])
    assert "uptime_kuma_data" in prod["volumes"]
    assert any(str(v).startswith("uptime_kuma_data:")
               for v in kuma["volumes"])
    # every other prod service stays behind Caddy
    for name, service in prod["services"].items():
        if name not in ("caddy", "uptime-kuma"):
            assert "ports" not in service, name


def test_every_container_log_is_bounded():
    """json-file keeps logs forever by default; a full disk takes the
    database down first."""
    for name in ("docker-compose.yml", "docker-compose.prod.yml"):
        compose = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))
        for service_name, service in compose["services"].items():
            options = (service.get("logging") or {}).get("options") or {}
            assert options.get("max-size") and options.get("max-file"), \
                f"{name}: {service_name}"


# ------------------------------------------------ A7 .env.example drift

def _env_example() -> tuple[dict[str, str], set[str]]:
    live: dict[str, str] = {}
    commented: set[str] = set()
    for line in (ROOT / ".env.example").read_text(
            encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            body = stripped.lstrip("#").strip()
            key = body.split("=", 1)[0]
            if "=" in body and key.isupper() and key.replace("_", "").isalnum():
                commented.add(key)
            continue
        if "=" in stripped:
            key, value = stripped.split("=", 1)
            live[key] = value
    return live, commented


def test_every_setting_is_documented_in_env_example():
    live, _ = _env_example()
    missing = [name.upper() for name in Settings.model_fields
               if name.upper() not in live]
    assert not missing, f"missing from .env.example: {missing}"


def test_env_example_documents_every_variable_the_ops_side_reads():
    import re
    live, commented = _env_example()
    documented = set(live) | commented
    wanted = set()
    for name in ("docker-compose.yml", "docker-compose.prod.yml",
                 "docker-compose.override.yml"):
        wanted |= set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)",
                                 (ROOT / name).read_text(encoding="utf-8")))
    wanted |= set(re.findall(r"\{\$([A-Z][A-Z0-9_]*)\}",
                             (ROOT / "Caddyfile").read_text(encoding="utf-8")))
    wanted |= {"BACKUP_DIR", "BACKUP_REMOTE", "BACKUP_REMOTE_PORT",
               "BACKUP_KEEP_DAYS", "BACKUP_MIN_KEEP", "BACKUP_PING_URL",
               "BACKUP_PYTHON", "DB_PASSWORD", "DOMAIN", "ACME_EMAIL",
               "TEST_DATABASE_NAME", "TEST_REDIS_DB"}
    for var in ("BACKUP_DIR", "BACKUP_REMOTE", "BACKUP_REMOTE_PORT",
                "BACKUP_KEEP_DAYS", "BACKUP_MIN_KEEP", "BACKUP_PING_URL",
                "BACKUP_PYTHON"):
        assert var in _script("backup.sh"), var
    assert not wanted - documented, sorted(wanted - documented)


def test_env_example_holds_placeholders_not_pins():
    """Empty = the code default. The EXTRACT_PROMPT_VERSION=1 pin kept
    an unqualified pack in service behind the config default's back."""
    live, commented = _env_example()
    assert live["EXTRACT_PROMPT_VERSION"] == ""
    # only the two dev-plumbing values that make `cp .env.example .env`
    # + `make up` work are filled; everything else is a placeholder
    filled = {k for k, v in live.items() if v}
    assert filled == {"DATABASE_URL", "RAW_STORE_PATH"}
    # TEST_* would reach the containers' pytest as '' and break int()
    assert {"TEST_DATABASE_NAME", "TEST_REDIS_DB"} <= commented
    assert "TEST_REDIS_DB" not in live


def test_a_dash_switches_a_printed_text_off(monkeypatch):
    """env_ignore_empty makes QUOTE_PAYMENT_TERMS= load the DEMO default;
    '-' is the way to print no such line on the customer's PDF."""
    from app.config import printed
    assert printed("-") == "" and printed(" - ") == ""
    assert printed("Zahlbar sofort") == "Zahlbar sofort"
    assert printed(None) == ""
    monkeypatch.setattr(settings, "company_footer_lines", "-")
    assert settings.company_footer_line_list == []
    monkeypatch.setattr(settings, "company_footer_lines", "A | - | B")
    assert settings.company_footer_line_list == ["A", "B"]


def test_empty_placeholders_load_as_code_defaults(monkeypatch):
    # process env beats the file: the dev container exports the box's
    # own .env (demo letterhead) through env_file
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    loaded = Settings(_env_file=str(ROOT / ".env.example"))
    defaults = {name: field.default
                for name, field in Settings.model_fields.items()}
    for name in ("extract_prompt_version", "imap_port", "margin_floor_pct",
                 "tender_countries", "base_url", "company_name",
                 "retention_months", "sentry_dsn"):
        assert getattr(loaded, name) == defaults[name], name


def test_shell_scripts_are_lf_in_the_working_tree():
    """Git on Windows (core.autocrlf) wrote the ops scripts with CRLF;
    Git Bash tolerated it, Linux bash in the bind-mounted dev container
    (and on the server) died on `set -euo pipefail\r`. .gitattributes
    pins *.sh to LF; this catches a checkout that bypassed it."""
    scripts = sorted((ROOT / "scripts").rglob("*.sh"))
    assert scripts                      # backup, deploy, restore
    for path in scripts:
        assert b"\r" not in path.read_bytes(), path


def test_dockerfile_runs_as_non_root_and_deploy_syncs_volume_ownership():
    """Production containers run as non-root appuser (UID 1000 matching
    default Linux dev bind mounts), deploy.sh syncs existing named-volume
    ownership before startup, and restore.sh restores with appuser
    ownership."""
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ARG APP_UID=1000" in dockerfile
    assert "USER appuser" in dockerfile
    assert dockerfile.strip().splitlines()[-1].strip() == "USER appuser"

    deploy = _script("deploy.sh")
    build = deploy.index("$COMPOSE build")
    chown = deploy.index("chown -R appuser:appuser /data/raw /code/evidence")
    migrate = deploy.index("alembic upgrade head")
    assert build < chown < migrate

    restore = _script("restore.sh")
    assert "chown -R appuser:appuser /data/raw" in restore
    assert "chown -R appuser:appuser /code/evidence" in restore


def test_dockerignore_excludes_pitch_packs_and_local_tooling():
    """COPY . . in Dockerfile must never bake local handoff docs, agent
    config, or pitch-pack directories into built images."""
    ignored = {
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for required in (".env", "CLAUDE.md", "HANDOFF*.md", ".claude",
                     "demo/Supplier-OS-Pitch-Pack*", "*.mp4"):
        assert required in ignored, required

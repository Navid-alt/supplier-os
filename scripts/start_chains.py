"""One idempotent entrypoint for every self-arming chain (2026-09-25).

    python -m scripts.start_chains               # arm what is configured
    python -m scripts.start_chains --status      # report only, arm nothing
    python -m scripts.start_chains kpi_snapshot  # just the named chain(s)

Runs at worker-container start (before `rq worker`, so a Redis loss or a
flushed instance re-arms on the next restart) and at the end of
deploy.sh. Safe to run any number of times:

  - a chain counts as ARMED when a job of its function is scheduled,
    queued or running on its queue. The chains' own re-arm guard
    (app.workers.queue.chain_already_armed) looks at the scheduled registry
    only, which misses a chain that was just enqueued for immediate
    execution — two starts in a row would have armed it twice.
  - a Redis lock serializes concurrent starts: deploy.sh and the
    restarting worker container run this at the same moment.
  - chains dormant by configuration (no IMAP_HOST, empty
    TENDER_SOURCES) are reported and left alone — activation stays a
    deliberate config step, never a side effect of a restart.

New chains: append a Chain(...) to CHAINS. The job itself must re-arm
in a finally, guarded by app.workers.queue.chain_already_armed, like
the ones below. A chain whose first run is not "now" (the monthly KPI
report fires on the 1st) or that owns its own idempotent starter (the
tender radar) names it as `starter`; everything else is enqueued for
immediate execution. Appending from another module works as long as
that module is imported before main() runs; an entry in the list below
is the reliable place.
"""

import argparse
import sys
from collections.abc import Callable
from dataclasses import dataclass, field

from app.config import settings
from app.workers.tenders import TENDER_JOB_TIMEOUT

LOCK_NAME = "supplier-os:start-chains"


def _always() -> bool:
    return True


@dataclass(frozen=True)
class Chain:
    name: str
    queue: str
    func: str                          # dotted path of the self-arming job
    configured: Callable[[], bool] = field(default=_always)
    dormant_hint: str = ""             # what to set to activate it
    job_timeout: int | None = None     # None = the queue default
    # dotted path of the chain's own idempotent starter; None = enqueue
    # the job now. A starter returns the job, None (already armed) or a
    # {"status": started|already_armed|dormant, "job_id"} dict.
    starter: str | None = None

    @property
    def func_name(self) -> str:
        return self.func.rsplit(".", 1)[1]


CHAINS: list[Chain] = [
    Chain("intake", "intake", "app.workers.intake.poll_intake",
          configured=lambda: bool(settings.imap_host),
          dormant_hint="IMAP_HOST (+ IMAP_USER/IMAP_PASSWORD) in .env"),
    Chain("kpi_snapshot", "followup",
          "app.workers.followup.kpi_snapshot_job"),
    Chain("redaction", "followup", "app.workers.followup.redaction_job"),
    # same timeout as the chain's own re-arm: the 600s queue default
    # would kill the run most likely to be long (the first one)
    Chain("tender_radar", "tenders", "app.workers.tenders.tender_poll_job",
          configured=lambda: bool(settings.tender_source_list),
          dormant_hint="TENDER_SOURCES in .env (z.B. ted,doee,kerndaten)",
          job_timeout=TENDER_JOB_TIMEOUT,
          starter="app.workers.tenders.start_chain"),
    # monthly one-pager: scheduled for the next 1st 06:00 Vienna, never
    # run on arming (the weekly cumulative chain above stays as it is)
    Chain("kpi_monthly", "followup", "app.workers.kpi.kpi_monthly_job",
          starter="app.workers.kpi.arm_kpi_monthly_chain"),
]


def is_armed(chain: Chain) -> bool:
    """Scheduled (the chains' own guard), queued or running. A job
    stranded in the started registry by a killed worker still counts:
    RQ's registry cleanup retries it (or fails it visibly), and its
    finally re-arms the chain."""
    from app.workers.queue import chain_already_armed, chain_queued_or_running

    return (
        chain_already_armed(chain.func_name, queue=chain.queue)
        or chain_queued_or_running(chain.func_name, queue=chain.queue)
    )


def arm(chain: Chain) -> tuple[str, str]:
    """(state, detail) after arming: armed / already-armed / dormant."""
    if chain.starter is None:
        from app.workers.queue import enqueue
        job = enqueue(chain.queue, chain.func, job_timeout=chain.job_timeout)
        return "armed", f"job {job.id}"
    from rq.utils import import_attribute
    started = import_attribute(chain.starter)()
    if isinstance(started, dict):
        status = started.get("status")
        if status == "started":
            return "armed", f"job {started.get('job_id')}"
        if status == "already_armed":
            return "already-armed", ""
        if status == "dormant":
            return "dormant", chain.dormant_hint
        raise RuntimeError(f"starter answered {started!r}")
    if started is None:
        return "already-armed", ""
    when = getattr(started, "enqueued_at", None)
    return "armed", f"job {started.id}" + (
        "" if when else " (eingeplant)")


class SchemaBehind(RuntimeError):
    """The database is not at the code's migration head."""


def schema_state() -> tuple[str | None, str]:
    """(database revision, code head). The worker container runs this
    script BEFORE anyone ran `alembic upgrade head` after a code update
    (compose starts the worker, the migration comes next): a chain armed
    then fired at once against the old schema — the first live start
    after the demo-readiness build lost a whole DÖE poll batch to
    'column ... does not exist'."""
    import pathlib

    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import text

    from app.db import engine

    cfg = Config()
    cfg.set_main_option("script_location", str(
        pathlib.Path(__file__).resolve().parents[1] / "migrations"))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    with engine.connect() as conn:
        try:
            current = conn.execute(
                text("select version_num from alembic_version")).scalar()
        except Exception:
            current = None
    return current, head


def run(names: list[str] | None = None, status_only: bool = False,
        chains: list[Chain] | None = None) -> list[tuple[str, str, str]]:
    """(chain, state, detail) per chain. States: armed (started now),
    already-armed, dormant, error — or, with status_only, armed /
    missing / dormant. Arming refuses (SchemaBehind) while the database
    is not at the migration head; the start/deploy scripts run this
    again after `alembic upgrade head`."""
    chains = CHAINS if chains is None else chains
    if not status_only:
        current, head = schema_state()
        if current != head:
            raise SchemaBehind(
                f"Datenbank-Schema {current or 'leer'} ist nicht auf dem "
                f"Stand des Codes ({head}) — keine Kette gestartet; nach "
                f"'alembic upgrade head' erneut ausführen")
    unknown = set(names or ()) - {c.name for c in chains}
    if unknown:
        raise SystemExit(f"unbekannte Kette(n): {', '.join(sorted(unknown))}"
                         f" — bekannt: {', '.join(c.name for c in chains)}")
    selected = [c for c in chains if not names or c.name in names]
    results: list[tuple[str, str, str]] = []

    def one(chain: Chain) -> tuple[str, str, str]:
        if not chain.configured():
            return chain.name, "dormant", chain.dormant_hint
        if status_only:
            return (chain.name,
                    "armed" if is_armed(chain) else "missing", "")
        if is_armed(chain):
            return chain.name, "already-armed", ""
        state, detail = arm(chain)
        return chain.name, state, detail

    if status_only:
        return [one(chain) for chain in selected]

    from app.workers.queue import redis_conn
    with redis_conn.lock(LOCK_NAME, timeout=120, blocking_timeout=60):
        for chain in selected:
            # contained per chain: one bad entry must not leave the
            # others unarmed
            try:
                results.append(one(chain))
            except Exception as exc:
                results.append((chain.name, "error",
                                f"{type(exc).__name__}: {exc}"))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Arm every configured self-arming chain (idempotent)")
    parser.add_argument("names", nargs="*",
                        help="only these chains (default: all)")
    parser.add_argument("--status", action="store_true",
                        help="report the state, arm nothing")
    args = parser.parse_args(argv)
    try:
        results = run(args.names, status_only=args.status)
    except Exception as exc:          # Redis down, lock timeout
        print(f"start_chains: FEHLER {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 1
    for name, state, detail in results:
        print(f"{name:<14} {state:<14} {detail}".rstrip())
    failed = {"error"}
    if args.names and not args.status:
        # a chain asked for BY NAME that stays dormant is a failed
        # request, not a quiet no-op (the old start_tender_radar refused)
        failed.add("dormant")
    return 1 if any(state in failed for _, state, _ in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())

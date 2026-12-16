"""Arm the daily tender-radar chain — through scripts.start_chains, so an
already-armed chain is left alone. Refuses while TENDER_SOURCES is empty
(the radar is dormant by design); the job re-arms itself only while it
is configured. Check /ops/queues if it ever dies."""

from scripts.start_chains import main

if __name__ == "__main__":
    raise SystemExit(main(["tender_radar"]))

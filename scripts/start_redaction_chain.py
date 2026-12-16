"""Arm the weekly DSGVO retention scrub chain — through
scripts.start_chains, so an already-armed chain is left alone. Check
/ops/queues if it ever dies."""

from scripts.start_chains import main

if __name__ == "__main__":
    raise SystemExit(main(["redaction"]))

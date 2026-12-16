"""Arm the mailbox polling chain — through scripts.start_chains, so an
already-armed poller is left alone (running this twice used to start two
pollers). Refuses while IMAP_HOST is empty."""

from scripts.start_chains import main

if __name__ == "__main__":
    raise SystemExit(main(["intake"]))

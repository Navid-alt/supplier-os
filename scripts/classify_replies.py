"""Classify customer replies on SENT quotes that have no classification
yet — the sweep for replies that arrived while the LLM was unconfigured
or between an intake commit and its enqueue.

    python -m scripts.classify_replies            # list + enqueue
    python -m scripts.classify_replies --now      # run in this process
    python -m scripts.classify_replies --dry-run  # list only

Each classification is ONE schema-gated LLM call producing a proposal
event; nothing here changes an inquiry's status."""

import argparse

from app.db import SessionLocal
from app.workers.classify import classify_reply_job, pending_messages


def main(argv=None):
    ap = argparse.ArgumentParser(prog="scripts.classify_replies")
    ap.add_argument("--now", action="store_true",
                    help="classify in this process instead of enqueueing")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    session = SessionLocal()
    try:
        pending = [(str(m.id), m.subject) for m in pending_messages(session)]
    finally:
        session.close()
    print(f"{len(pending)} unclassified reply/replies on sent quotes")
    for message_id, subject in pending:
        line = f"  {message_id}  {subject or '(ohne Betreff)'}"
        if args.dry_run:
            print(line)
            continue
        if args.now:
            print(line + "  -> " + classify_reply_job(message_id))
        else:
            from app.workers.queue import enqueue
            job = enqueue("followup", classify_reply_job, message_id)
            print(line + f"  -> enqueued ({job.id})")


if __name__ == "__main__":
    main()

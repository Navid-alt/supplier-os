# Architecture & Engineering Decisions

This document summarizes the key design decisions, invariants, and trade-offs behind **Supplier OS** — a single-tenant B2B quote automation and DACH public tender desk.

---

## 1. Enforced State Machine & Pessimistic Row Locking

- **Where:** [`app/state_machine.py`](../app/state_machine.py), [`app/tenders/procedure.py`](../app/tenders/procedure.py), [`tests/test_db_guards.py`](../tests/test_db_guards.py)
- **Decision:** Every inquiry and tender procedure moves exclusively through `transition()`, which executes `SELECT ... FOR UPDATE`, validates the target edge against the current database row (never stale in-memory state), enforces `HUMAN_ONLY` edges by rejecting `worker:*` actors (`HumanRequired`), and appends an audit event in the **same transaction** as payload writes. All status vocabularies are mirrored as PostgreSQL `CHECK` constraints (`INQUIRY_STATUSES`, `QUOTE_STATUSES`, `CLARIFICATION_STATUSES`, `FOLLOWUP_STATUSES`, `TENDER_PROCEDURE_STATUSES`) and pinned in unit tests.
- **Trade-off:** Pessimistic row locks were chosen over optimistic version counters because single-tenant throughput (tens to hundreds of inquiries/day across a handful of workers) has negligible lock contention, while pessimistic locking makes concurrent transition races unconditionally impossible.

## 2. Narrow, Eval-Gated LLM Boundary

- **Where:** [`app/prompt_packs.py`](../app/prompt_packs.py), [`prompts/`](../prompts/), [`evals/`](../evals/), [`scripts/check_prompt_evals.py`](../scripts/check_prompt_evals.py)
- **Decision:** LLMs are strictly confined to unstructured-text tasks (`extract`, `draft`, `classify`, plus operator-triggered tender criteria extraction and Q&A cover-letter drafting). Every prompt lives in a versioned pack (`prompts/<task>/<model>/vN.md`), every call is persisted to `llm_call` (with out-of-band failure logging so rollbacks never erase observability), and every response passes a strict Pydantic schema gate.
- **Enforcement:** CI runs `scripts/check_prompt_evals.py` to fail any prompt pack lacking a recorded evaluation run (`scores.json`), and runs the replay-golden harness self-test (`evals.run --replay golden`). Matching, pricing, gap checking, and tender go/no-go verdicts never call an LLM.

## 3. At-Most-Once Outbound Mail Delivery

- **Where:** [`app/mailer.py`](../app/mailer.py), [`app/workers/drafting.py`](../app/workers/drafting.py), [`app/workers/followup.py`](../app/workers/followup.py), [`app/review.py`](../app/review.py)
- **Decision:** Because SMTP is non-transactional, worker-driven sends (`send_clarification_job`, `send_followup_job`, internal follow-up notices) commit a `"sending"` claim **before** opening the SMTP connection:
  - If connection/TLS/login fails (`MailerConnectFailed`), nothing left the host — the claim is safely released so RQ retries can proceed.
  - If a failure occurs during or after `send_message`, the row remains in `"sending"` and subsequent retries raise `UnresolvedSend` to the failed-job registry for human verification rather than double-mailing a customer.
  - In synchronous quote approval (`approve_and_send`), the `APPROVED -> SENT` state transition and `OutboundMessage` row commit immediately after SMTP succeeds; follow-up row creation and RQ scheduling execute in a separate post-commit session so downstream DB/queue outages can never roll back an already-mailed quote.

## 4. Deterministic Matching, Pricing & Evidence Assessment

- **Where:** [`app/matching.py`](../app/matching.py), [`app/pricing.py`](../app/pricing.py), [`app/quoting.py`](../app/quoting.py), [`app/tenders/gonogo.py`](../app/tenders/gonogo.py), [`app/tenders/evidence_rules.py`](../app/tenders/evidence_rules.py)
- **Decision:** Every commercial and compliance decision is deterministic and records its reasoning at creation time:
  - **Catalog matching:** 3-layer pipeline (exact/near article number via a stateless integer-offset `ArticleIndex` -> exact attribute match with DATANORM temperature limits -> fuzzy fallback). Excluded articles are surfaced with reasons rather than silently dropped.
  - **Pricing:** Specific-wins discount precedence (`article > Rabattgruppe > family > customer`), multiplicative stacking in ratified order, `Decimal` arithmetic with `ROUND_HALF_UP`, newest-evidence-wins cost resolution, and margin-floor / discount-anomaly / customer-history alerts.
  - **Public tenders:** Pure, DB-free evidence rules (`app/tenders/evidence_rules.py`, AST-guarded in `tests/test_shared_utils.py`) evaluate documentary evidence against procedure criteria and Stichtag deadlines.

## 5. Fail-Closed Ingestion & Rollback-Safe File Storage

- **Where:** [`app/tenders/safexml.py`](../app/tenders/safexml.py), [`app/tenders/documents.py`](../app/tenders/documents.py), [`app/rawstore.py`](../app/rawstore.py)
- **Decision:** Untrusted XML, ZIP archives, and attachments from external procurement portals and customer emails fail closed:
  - A zero-dependency stdlib `expat` prolog guard (`safexml.py`) rejects `<!DOCTYPE` / DTD / entity-expansion payloads across UTF-8 and UTF-16 before `ElementTree` parses anything; tests enforce that no other module in `app/tenders/` calls `ET.fromstring` directly.
  - External HTTP downloads stream through `_bounded_get` with explicit byte caps; ZIP unpacking enforces entry-count, per-member uncompressed byte, and total extracted byte budgets; deduplication hashes files in 64 KiB chunks.
  - Every file written to the raw store registers with `rawstore.discard_unless_committed(session, ...)`, which hooks SQLAlchemy's `after_transaction_end` to automatically unlink files if the transaction rolls back.

## 6. GDPR / DSGVO Privacy by Construction

- **Where:** [`app/redaction.py`](../app/redaction.py), [`app/logging_config.py`](../app/logging_config.py), [`app/observability.py`](../app/observability.py)
- **Decision:** Personal data is separated from append-only audit facts (`ReviewerNote` stores free text referenced by `note_id` from `InquiryEvent`, and `Correction.confirmed` is recorded explicitly at write time). Automated weekly retention scrubbing and Art. 17 erasure blank personal content (`redacted_at`) while preserving aggregate KPI accuracy. Structured log formatting and optional EU Sentry integration scrub email addresses, tokens, and session cookies.

## 7. One-Way Layering & Operational Isolation

- **Where:** [`app/main.py`](../app/main.py), [`app/routes/`](../app/routes/), [`app/review_queries.py`](../app/review_queries.py), [`app/inbox_queries.py`](../app/inbox_queries.py), [`docker-compose.yml`](../docker-compose.yml)
- **Decision:**
  - Read models (`review_queries.py`, `inbox_queries.py`) are cleanly separated from write mutations (`review.py`), with an AST test enforcing zero imports from `app.review` inside `app/review_queries.py`.
  - Long-running daily tender polling runs on its own `tenders` queue and dedicated `worker-tenders` container so an hour-long procurement poll never blocks an approved customer clarification email on the quote pipeline worker.
  - FastAPI layers `X-Request-ID` correlation (outermost), defensive HTTP security headers, SPA route interception, and HTTPS CSRF `Origin` validation cleanly via LIFO middleware ordering, backed by Redis-atomic magic-link rate limiting and `psycopg` connection pool tuning.

# Supplier OS

[![CI](https://github.com/Navid-alt/supplier-os/actions/workflows/ci.yml/badge.svg)](https://github.com/Navid-alt/supplier-os/actions/workflows/ci.yml)

**Human-in-the-loop quote automation and DACH public tender desk for technical wholesalers.**

Supplier OS ingests messy B2B customer inquiries (email, Excel, PDF, scans/photos), extracts structured technical specifications, checks mandatory requirements, matches articles deterministically against a versioned product catalog, calculates guarded prices, and drafts quotes or clarification emails — while **enforcing that a human approves every external message before it leaves the system**. Alongside the quote desk, a public tender module monitors TED, DÖE, and Austrian Kerndaten/eForms feeds, extracts participation criteria, checks documentary evidence against a versioned library, and assembles submission-ready bid packages.

Single-tenant by design (one deployment = one organization). Full German and English UI (`DE · EN` toggle) with automatic customer-language detection (`de` / `en`).

## Architecture & Enforced State Machine

```mermaid
flowchart LR
    IMAP["IMAP / Manual Capture\n(email, xlsx, pdf, OCR)"] --> R["received"]
    R --> P["parsing"]
    P --> E["extracting\n(LLM #1 · Pydantic gate)"]
    E --> G["gap_check\n(deterministic rules)"]
    G -->|missing specs| AC["awaiting_clarification\n(LLM #2 draft -> human gate)"]
    AC -->|customer reply| E
    G -->|complete| M["matching\n(article / attribute / fuzzy)"]
    M --> PR["pricing\n(specific-wins + margin guard)"]
    PR --> IR["in_review\n(React Review Desk)"]
    IR ==>|"HUMAN ONLY"| AP["approved"]
    AP --> S["sent\n(PDF + ERP CSV/XLSX + follow-ups)"]
    S -->|reply| CL["classify\n(LLM #3 proposal)"]
    CL ==>|"HUMAN ONLY"| WL["won / lost"]
```

### Engineering Highlights

- **Enforced state-machine & DB invariants**: Workers never mutate `inquiry.status` directly — `app/state_machine.py` (`transition()`) locks rows, appends audit events in the same transaction as payload writes, and rejects worker attempts on human-only edges (`HumanRequired`). Every status vocabulary is pinned by PostgreSQL `CHECK` constraints, `INQUIRY_STATUSES` / `state_machine.S` parity is tested in `tests/test_state_machine.py`, and DB-level guards (row locking, `CHECK` enforcement, human-only gates) are verified against real PostgreSQL in `tests/test_db_guards.py`.
- **Strict, eval-gated LLM boundary**: Only three narrow tasks touch an LLM (`extract`, `draft`, `classify`, plus optional tender criteria/cover-letter helpers). Every prompt lives in a versioned pack (`prompts/`), every call is logged to `llm_call`, every response passes a strict Pydantic schema gate, and CI refuses prompt packs without a recorded eval run (`scripts/check_prompt_evals.py`).
- **Deterministic matching, pricing & compliance**: Catalog matching (with DATANORM temperature and exclusion-rule guards), hierarchical discount precedence (`article > Rabattgruppe > family > customer`), margin-floor alerts, tender go/no-go verdicts, and evidence Stichtag checks are 100% deterministic with creation-time explanations.
- **Hardened XML & file ingestion**: Custom zero-dependency `expat` prolog guard (`app/tenders/safexml.py`) blocks DTD/XXE payloads across UTF-8/UTF-16 encodings; ZIP extraction enforces member-count and total-byte budgets against decompression bombs; raw-store writes clean up automatically on transaction rollback.
- **Privacy & GDPR by construction**: Append-only audit trail paired with automated retention scrubbing (`redacted_at`) and Art. 17 erasure (`app/redaction.py`) that blanks personal content while keeping aggregate KPI statistics intact; structured logging (`app/logging_config.py`) and optional Sentry reporting (`app/observability.py`) scrub emails and session tokens.
- **Bilingual UI & comprehensive test suite**: FastAPI backend split into domain routers (`app/routes/`) with Pydantic v2 request/response schemas (`app/schemas.py`, `app/response_schemas.py`), Redis-backed rate limiting, defensive HTTP security headers, `X-Request-ID` log correlation, React + TypeScript + Tailwind SPA (`ui/`) with route-level code splitting and error boundaries, verified in CI by `ruff`, `mypy` (**36 core modules**), **1,660+ pytest tests** against real PostgreSQL + Redis, and **29 Vitest + React Testing Library** frontend tests.

## Screenshots

| Quote Inbox & Follow-up Worklist | Review Desk — Specific-Wins Discounts & Margin Guardrail |
| --- | --- |
| ![Inbox](docs/images/inbox.png) | ![Review Desk](docs/images/review_guardrails.png) |

**Public Tender Desk — Deterministic Go/No-Go Verdict & Evidence Library Check**

![Tender Evidence Check](docs/images/tender_evidence.png)

## Quickstart: Zero-API-Key English Recorded Demo

Run the full 12-inquiry + public-tender showcase locally with **no external LLM API keys and no outbound email** (all LLM calls replay committed recordings and all outbound messages go to the in-app outbox sink). Requires Docker (with Compose v2) and Node.js 20+:

```bash
# 1. Configure local demo environment (mail sink enabled, local login)
cp .env.example .env
# Set SECRET_KEY=dev-secret-change-me, REVIEWER_EMAILS=sales@alpenarmatur.example.at,
# MAIL_SINK_DIR=outbox, and MAIL_SINK_FROM=quotes@alpenarmatur.example.at in .env

# 2. Build the UI, then start Postgres (pgvector), Redis, API, and RQ worker
make ui && make up && make migrate

# 3. Load and run the recorded English demo dataset, then print a one-time login link
docker compose exec -T -e LLM_PROVIDER=recorded -e LLM_RECORDINGS_DIR=demo/recordings \
  -e LLM_MODEL=kimi-k3 api python -m scripts.demo --lang en reset
docker compose exec -T -e LLM_PROVIDER=recorded -e LLM_RECORDINGS_DIR=demo/recordings \
  -e LLM_MODEL=kimi-k3 api python -m scripts.demo --lang en run
docker compose exec -T api python -m scripts.demo --lang en tender
docker compose exec -T api python -m scripts.login_link sales@alpenarmatur.example.at
```

Open the printed login URL (append `&lang=en` to open in English, or toggle **DE · EN** top-right) in your browser to explore:
- **Inbox & Review Desk** (`/`): 12 realistic inquiries (clean mail, hostile Excel with merged cells & footnotes, PDF with temperature limits, OCR'd photo, discount-group precedence, margin alert, repeat-order reference, forwarded email, reply classification).
- **Outbox** (`/postausgang`): Every generated quote email, PDF attachment, and clarification draft captured safely in the mail sink.
- **Tender Desk & Evidence Library** (`/tenders`, `/nachweise`): Public procurement go/no-go assessment, criterion-to-evidence matching, and bid-package manifest checks.
- **KPIs** (`/kpis`): Event-trail metrics with verbatim definitions and monthly PDF reports.

> On Windows, `Demo starten (EN).cmd` / `Demo starten.cmd` automate the full startup flow. See [docs/DEMO.md](docs/DEMO.md) for the complete 8-minute walkthrough.

## Running Tests & Quality Checks

```bash
# Lint & static type checking (zero errors enforced in CI)
ruff check app scripts tests evals
mypy

# Backend test suite (auto-isolates into <db>_test and Redis DB 15 via tests/conftest.py)
pytest -q

# Eval harness self-test & prompt-pack gate
python -m scripts.load_golden_cases
python -m evals.run extract --model reference --prompt-version 0 --replay golden
python scripts/check_prompt_evals.py

# Frontend unit tests & TypeScript/Vite production build
cd ui && npm test && npm run build
```

For parallel test runs across worktrees or CI shards, override `TEST_DATABASE_NAME` and `TEST_REDIS_DB` in the shell environment (never in `.env`). Two OCR tests skip automatically on hosts without `tesseract`.

## Project Structure

```text
app/
  main.py              FastAPI app assembly, CSRF/auth middleware, health & SPA mount
  schemas.py           Pydantic v2 request models & validators
  response_schemas.py  Pydantic v2 OpenAPI response models
  routes/              Domain routers (auth, inquiries, review, clarifications, followups, kpis, tenders, ops)
  models/              SQLAlchemy 2.0 ORM package (base, inquiry, catalog, eval, tender)
  state_machine.py     Row-locked inquiry transitions & human-only gates
  review.py            Review mutations, spec/match/price overrides, approval gates
  review_queries.py    One-way read-model bundle assembly for the review UI
  inbox_queries.py     Paginated inbox queries & pre-aggregated badge projection
  matching.py          Deterministic 3-layer catalog matcher + reasoning
  pricing.py           Specific-wins discount engine & margin/anomaly guards
  normalization.py     Field normalization parsers + normalization_tables.py vocabularies
  kpi.py / kpi_copy.py Pure audit-trail KPI computation + DE/EN copy tables
  prompt_packs.py      Shared prompt-pack loader, fence stripping & Pydantic parsing
  logging_config.py    PII-scrubbing structured logging + X-Request-ID correlation
  observability.py     Optional EU Sentry integration with recursive PII scrubbing
  redaction.py         GDPR retention scrub & Art. 17 erasure
  tenders/             TED/DÖE/Kerndaten/eForms pollers, SafeXML, criteria, evidence_rules, packages
  workers/             RQ stage workers & self-arming scheduled chains
ui/
  src/                 React 18 + TypeScript + Tailwind SPA (pages, components, hooks, DE/EN i18n)
  tests/               27 Vitest + React Testing Library tests (API, i18n, dialogs, inbox, error boundary)
evals/                 Golden datasets & offline/live evaluation harness
scripts/               Importers (DATANORM, ERP, EK, rules), demo runner, ops scripts
migrations/            Alembic schema migrations (PostgreSQL 16 + pgvector)
tests/                 1,660+ unit, integration, DB-guard, API, security, ops, and i18n drift tests
docs/
  ARCHITECTURE.md      Key architecture decisions, invariants & trade-offs
  OPERATIONS.md        Production deployment, backups, chains, CLIs & hardening checklist
  DEMO.md              8-minute interactive demo script & dataset guide
```

## Documentation & License

- **Architecture Decisions & Trade-offs**: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Production Operations & Deployment Runbook**: [docs/OPERATIONS.md](docs/OPERATIONS.md)
- **Interactive Demo Guide**: [docs/DEMO.md](docs/DEMO.md)
- **Security Policy**: [SECURITY.md](SECURITY.md)
- **License**: [MIT](LICENSE)

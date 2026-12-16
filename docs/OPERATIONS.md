# Operations Runbook

Production deployment, scheduled chains, data imports, backups, observability, and hardening checklist for **Supplier OS**.

## Deploy / Update an Instance

```bash
bash scripts/deploy.sh --init     # first deploy (no pre-backup)
bash scripts/deploy.sh            # update: backup -> pull -> build -> migrate -> up
```

Before touching anything, `scripts/deploy.sh` verifies that `.env` defines a real, URL-safe `DB_PASSWORD` matching `DATABASE_URL`, `DOMAIN`, `ACME_EMAIL`, `SECRET_KEY`, `REVIEWER_EMAILS`, and an `https://` `BASE_URL`, and asserts the rendered compose config publishes nothing outside ports 80/443 (everything else bound to `127.0.0.1` only) and carries no source bind mounts. Before starting the updated containers (`up -d`), it prepares volume ownership and runs `alembic upgrade head`; after `up -d`, it arms all scheduled chains, installs the nightly backup cron line (idempotent, marker `# supplier-os nightly backup`), and only reports success once `/health/ready` responds `200`.

## Scheduled Chains (Self-Arming RQ Jobs)

```bash
docker compose exec worker python -m scripts.start_chains           # arm
docker compose exec worker python -m scripts.start_chains --status  # inspect
```

One idempotent entrypoint manages every self-arming chain:

- **IMAP intake poll** (active when `IMAP_HOST` is set)
- **Weekly KPI snapshot**
- **Monthly KPI report** (scheduled for the 1st, 06:00 Europe/Vienna — arming never runs it immediately)
- **Weekly GDPR retention scrub**
- **Daily tender radar** (active when `TENDER_SOURCES` is set; runs on the dedicated `tenders` queue)

The worker container runs `scripts.start_chains` on startup before `rq worker`, so a restarted or flushed Redis re-arms automatically. Re-running never duplicates chains (scheduled, queued, and running jobs are checked under a Redis lock).

The daily tender chain runs `poll -> document links -> eForms XML -> criteria -> re-assessment of open procedures -> bid-arc reminders -> evidence-library expiry summary`, with per-stage containment so failures surface in `/ops/queues` without halting the chain.

## Catalog, Pricing, and Customer Imports

```bash
# Supplier DATANORM (ARI/KSB dialects; multi-part files = ONE batch)
python -m scripts.import_datanorm DATANORM.001 [DATANORM.002.001] [--activate]

# Generic ERP catalog export (CSV/XLSX) with JSON column mapping
python -m scripts.import_catalog export.xlsx --mapping config/catalog_mapping.json [--activate] [--dry-run]

# Purchase prices (EK) as an INSERT-only versioned overlay keyed by article number
python -m scripts.import_cost_prices ek.csv [--mapping ...] [--valid-from YYYY-MM-DD] [--dry-run]

# Price rules (YAML/JSON), INSERT-only versions
python -m scripts.import_price_rules config/price_rules.yaml [--dry-run] [--retire-missing]

# Customer master data (customer number, name, domains, contacts)
python -m scripts.import_customers kunden.csv [--dry-run]
```

Key behaviors:
- Catalog batches import **inactive** by default; matching always runs against one pinned batch.
- Discount precedence is **most specific wins** (`article > Rabattgruppe > product family > all`); `floor_margin` rules warn in review and never silently alter prices. See `config/price_rules.example.yaml` and `config/catalog_mapping.example.json`.
- DATANORM temperature attributes (`max. Temp.`, `Temp.-Grenze`, `Mediumtemperatur`) or mapped `t_max` columns gate temperature matching; positions stating a temperature never auto-match articles without a known `t_max`.
- Optional deployment-specific matcher exclusions live in `config/matching_rules.json` (template: `config/matching_rules.example.json`). A malformed file fails matching jobs loudly by design.
- `import_customers` is idempotent and additive; freemail domains are rejected for domain-level matching (only exact contact rows bind freemail senders).
- ERP quote export: `GET /inquiries/{id}/quote.csv|xlsx` (`ERP_EXPORT_CONFIG` JSON column spec; empty = built-in German layout).

## Intake, Review, and Follow-Ups

- **Manual capture (`/capture`)**: Phone notes, WhatsApp screenshots, and pasted emails pass through the same ingestion pipeline as IMAP. Without a mailable sender, the gap stage parks the inquiry for phone clarification; `PATCH /inquiries/{id}/sender` recovers it. Caddy caps `POST /inquiries/capture` at 100 MiB.
- **Attachments**: `xlsx`, `xls`, `csv`/`tsv`/`txt`, `docx`, `eml` (forwarded emails), `pdf` (with OCR fallback), and images. Unsupported containers (`.doc`, `.msg`, `.zip`) are explicitly flagged to the extractor as unreadable.
- **`INTERNAL_DOMAINS`**: Own mail domains — forwarded internal emails bind the original customer sender so replies go to the customer. `FREEMAIL_DOMAINS_EXTRA` extends the freemail list.
- **Staff replies**: Replies to internal notifications (D3/D20 reminders, magic links) are logged at `GET /ops/staff-replies` and never create customer inquiries.
- **Confidence gating**: Readings below `CONFIDENCE_THRESHOLD` (default `0.85`) surface as uncertain and block auto-matching until a reviewer confirms or corrects them.
- **Follow-ups and reply proposals**:
  ```bash
  python -m scripts.followups_run [--inquiry UUID] [--as-of YYYY-MM-DD] [--dry-run]
  python -m scripts.classify_replies [--dry-run|--now]
  ```
  `FOLLOWUP_CADENCE_DAYS` and `FOLLOWUP_CADENCE_KINDS` pair by position (default: D3 internal reminder, D5/D12 customer template drafts requiring human approval, D20 internal escalation to `ESCALATION_EMAIL`). Customer replies to sent quotes receive one classification call proposing `won` / `lost` / `question` / `negotiating` / `other` for human confirmation.

## KPIs, Shadow Mode, and Diagnostic Batches

```bash
python -m scripts.login_link reviewer@example.com [--base-url https://...]
python -m scripts.shadow import export.xlsx [--mapping "unit_price=EP netto"] [--force]
python -m scripts.shadow report [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--xlsx out.xlsx] [--json out.json]
python -m scripts.diagnostic ingest <folder> --batch <name>
python -m scripts.diagnostic export <name> review.xlsx
python -m scripts.diagnostic score <name> review.xlsx [--final] [--out folder]
python -m scripts.diagnostic purge <name>
```

- **KPIs (`/kpis`)**: Period selector, verbatim metric definitions with denominators, audited INSERT-only time-to-quote baseline entries, and monthly PDF reports (`GET /kpis/report.pdf?month=YYYY-MM`).
- **Mail sink (`MAIL_SINK_DIR`)**: Writes every outbound email as an RFC822 `.eml` file instead of sending via SMTP; `/postausgang` lists them (login links are written for local demo use but never exposed via the API).
- **Shadow mode (`SHADOW_MODE=true`)**: Forces all mail to the sink even if `SMTP_HOST` is set and renders a shadow banner in the UI; `scripts.shadow report` compares manual ERP quotes against system drafts.
- **Recorded LLM mode (`LLM_PROVIDER=recorded`)**: Replays recorded live answers keyed by `(task, model, prompt_version, sha256(messages))`; misses fail loudly and never fall back to live calls. `LLM_RECORD_TO` refuses customer inquiries and production-looking boxes.
- **Diagnostic batches**: Redacted sample sets run through capture with sink-only mail; `score --final` stamps the report date and arms an Art. 17 purge 30 days later (with the weekly redaction chain as backstop).

## Tender Desk CLIs

```bash
python -m scripts.tender_documents --eforms
python -m scripts.tender_poll --reparse-deadlines [--source ted|at_eforms|doee|kerndaten]
python -m scripts.tender_assess --reassess
python -m scripts.tender_assess --reminders
python -m scripts.evidence list [--kind K] [--all] [--soon-days N]
python -m scripts.tender_package <procedure-id> --answer "Buyer question" --fakt "..."
```

- Procedures whose deadlines have all passed without a bid decision move to `expired` (reversible on deadline extension).
- Evidence Stichtag checks validity and freshness against the procedure's **latest** lot deadline.
- `/nachweise` (`GET /evidence`) exposes the evidence library with expiry status (`gültig`, `läuft bald ab`, `abgelaufen`, `noch nicht gültig`, `ersetzt`).
- `--answer` writes draft answers into `evidence/packages/<id>/50_Antworten/` and clears `package_ready` sign-off until re-approved.

## Evals & Prompt Packs

```bash
python -m scripts.load_golden_cases
python -m evals.run extract --model reference --prompt-version 0 --replay golden
python -m evals.run gap_check --model engine --prompt-version 0
python -m evals.run match --model engine --prompt-version 0
python -m evals.run tender_extract --model reference --prompt-version 0 --replay golden
python -m evals.run classify --model kimi-k3 --prompt-version 1 [--replay golden]
python scripts/check_prompt_evals.py
```

Note: replay runs update timestamps/run IDs in `evals/scores.json`; revert that diff unless a score genuinely changed.

## Health, Logging, and Monitoring

- `GET /health` — liveness probe.
- `GET /health/ready` — readiness probe verifying Postgres, Redis, and at least one live RQ worker heartbeat (`503` otherwise) plus aggregate failed-job counts per queue (unauthenticated, no hostnames or job payloads).
- **Structured logging**: `app/logging_config.py` configures timestamped stderr logging (`LOG_LEVEL`, default `INFO`) with automatic scrubbing of email addresses and `token=`/`session=`/`sid=` values.
- **Sentry (optional)**: Set `SENTRY_DSN` (EU region, e.g. `*.de.sentry.io`) and `SENTRY_ENVIRONMENT`. Dormant until set; sends no default PII, no local variables, no request bodies, no traces, and scrubs every event via `before_send`.
- **Uptime Kuma (optional)**:
  ```bash
  docker compose -f docker-compose.yml -f docker-compose.prod.yml --profile monitoring up -d
  ssh -L 3001:127.0.0.1:3001 <host>    # then http://localhost:3001
  ```
  Monitor `http://api:8000/health/ready` and configure a push monitor URL for `BACKUP_PING_URL`.

## Backups & Restore Drills

```bash
bash scripts/backup.sh nightly
bash scripts/restore.sh backups/db-X.sql.gz --drill \
    backups/rawstore-X.tar.gz backups/evidence-X.tar.gz
```

- Captures `pg_dump` of `supplier_os` plus tarballs of `/data/raw` and `/code/evidence`. Every archive is verified (pg_dump completion footer + table presence; non-empty tar listing) before succeeding.
- **Off-site shipping**: Configure `BACKUP_REMOTE` + `BACKUP_REMOTE_PORT` (additive `rsync`, retention pruned by `scripts/backup_retention.py` keeping at least `BACKUP_MIN_KEEP=7` recent good archives regardless of `BACKUP_KEEP_DAYS=30`).
- **Restore drill (`--drill`)**: Restores into scratch DB `supplier_os_drill` (dropped on exit), compares row counts against live, verifies tar archives, and refuses dumps containing `\connect` or `CREATE DATABASE`.
- **Real restore**: Stop `api` and `worker`, then run `bash scripts/restore.sh backups/db-X.sql.gz` and follow the printed archive restore commands.
- On Windows Git Bash, scripts export `MSYS_NO_PATHCONV=1` to prevent path mangling.

## Deployment Hardening Checklist

Enforced structurally by code, Compose, or `deploy.sh`:
- [x] Non-root container user (`appuser`) across API and worker images
- [x] Base Compose file is prod-safe (no public DB/API ports, no `--reload`, no source bind mounts)
- [x] URL-safe `DB_PASSWORD` validated against `DATABASE_URL`
- [x] HTTPS via Caddy (Let's Encrypt, HSTS, `nosniff`, `DENY` frame policy) and `Secure` cookies + CSRF origin enforcement
- [x] Magic-link authentication with allowlist, single-use tokens, and rate limiting
- [x] Nightly verified backups with retention guard and restore-drill support
- [x] Self-arming chains re-armed on worker start and deploy
- [x] Readiness probe, PII-scrubbed logging, optional scrubbed Sentry, optional loopback Uptime Kuma
- [x] Automated GDPR retention scrub + Art. 17 erasure (`scripts.redact --purge` / `--contact`)
- [x] Container log rotation (`json-file`, 10 MB × 5 per service)

Per-host operator responsibilities:
- [ ] Host firewall (ports 22/80/443 only), SSH key-only login, unattended security upgrades
- [ ] Off-site backup credentials + initial verified restore drill
- [ ] Quarterly restore drill schedule
- [ ] DPA review before enabling external error reporting or live LLM providers on production mail

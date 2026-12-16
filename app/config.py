from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # env_ignore_empty: an empty `KEY=` line (every placeholder in
    # .env.example) means "use the default below" — a pinned copy of a
    # default in .env silently outlives the default it copied (the
    # EXTRACT_PROMPT_VERSION=1 pin kept an unqualified pack in service)
    model_config = SettingsConfigDict(env_file=".env", extra="ignore",
                                      env_ignore_empty=True)

    database_url: str = "postgresql+psycopg://supplier:supplier_dev@localhost:5432/supplier_os"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_recycle: int = 1800
    redis_url: str = "redis://localhost:6379"
    raw_store_path: str = "/data/raw"

    # Empty until a prompt pack + eval run exists for a provider. On purpose.
    llm_provider: str = ""
    llm_endpoint: str = ""
    llm_api_key: str = ""
    llm_model: str = ""              # e.g. kimi-k3
    # LLM_PROVIDER=recorded replays responses recorded from a live run
    # (app/llm.py) out of this directory — the demo runs without a
    # provider account. A missing recording FAILS the call; it never
    # falls back to live. Never the default: production sets a real
    # provider or nothing.
    llm_recordings_dir: str = ""
    # live mode only: additionally write every successful response as a
    # recording into this directory (empty = off). Demo data only:
    # recordings are out of reach of every scrub, so customer inquiries,
    # Diagnose samples and customer boxes are refused
    # (app.demobox.recording_refusal)
    llm_record_to: str = ""
    # pack used by the extraction worker — the best QUALIFIED pack (pinned
    # by test against evals/scores.json). v4 = contract v4 (temperatur +
    # lieferadresse), QUALIFIED LIVE 2026-09-25: 3 runs 182/182 each on
    # the 15-case set, 0 hallucinated, pre-existing fields unchanged
    # (v3's 139/139 subset). v1 had stayed the default after v3 qualified.
    extract_prompt_version: int = 4
    # pack used by the clarification drafting stage (LLM point #2). v2 =
    # v1 + the customer-language rule (English edition, 2026-09-27): the
    # draft is written in the language the context names ('de' | 'en',
    # from inquiry.language). QUALIFIED LIVE 2026-09-27: 42/42 rubric
    # checks over the 3 gap goldens x both languages (one 429 waited
    # out, never scored); v1 stays scored 18/18 under the old 6-check
    # rubric.
    draft_prompt_version: int = 2
    tender_extract_prompt_version: int = 3  # T4 criteria pack (QUALIFIED
    # 2026-08-06: 28/28 goldens, 0 over-extracted; v1 43% / v2 93% / v3
    # 100% — domain label review pending)
    tender_draft_prompt_version: int = 1  # T6 Begleitschreiben pack
    # LLM point #3: replies to a SENT quote -> proposal event (human
    # confirms). Below the threshold the proposal reads 'unklar' — one
    # global conservative value until labeled volume exists.
    classify_prompt_version: int = 1
    classify_min_confidence: float = 0.85
    # measured on the golden set: <= 242 output tokens incl. reasoning;
    # the 8000 global budget only inflated the rate-limit reservation
    classify_max_output_tokens: int = 2000
    llm_max_output_tokens: int = 8000  # generous: reasoning models think first
    # Live-call pacing, 0 = off (production default). > 0: one live
    # provider call at a time across every process sharing Redis, then
    # this many seconds of quiet before the next one starts. For
    # recording sessions and live evals on a rate-limited account.
    llm_min_interval_seconds: float = 0.0
    # With LLM_RECORD_TO: answer from an existing recording of the EXACT
    # request and call live only to fill a miss, so a re-run of a
    # recording session never pays (or queues) twice. evals.run refuses
    # it: a reused recording is never a model score.
    llm_record_reuse: bool = False
    # Principle 5 in the backend: a stated field read below this
    # confidence is flagged 'unsicher' — never a gap (no over-ask), never
    # auto-chosen on by the matcher, cleared by a reviewer's correction.
    # 0.85 is the brief's PLACEHOLDER: one global conservative threshold
    # until >=50 labeled instances per field type exist (evals.calibration
    # then recommends per-field values; kimi-k3 0.9+ bucket measured 99%
    # accurate at n=78).
    confidence_threshold: float = 0.85

    # Intake mailbox (forwarding-rule target). Empty = poller dormant —
    # same pattern as the LLM config: wiring exists, activation is a
    # deliberate step once the real mailbox is decided.
    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"
    intake_poll_seconds: int = 60
    # The wholesaler's OWN mail domains (comma list). A mail from one of
    # them is an employee forwarding a customer's inquiry: the ORIGINAL
    # sender from the forward block becomes the inquiry's sender (customer
    # match + reply target). Empty = no sender is treated as internal.
    internal_domains: str = ""
    # extra freemail domains on top of app.intake.FREEMAIL_DOMAINS —
    # these never domain-match a customer (exact contacts still do)
    freemail_domains_extra: str = ""

    @property
    def internal_domain_list(self) -> set[str]:
        return {d.strip().lower().lstrip("@")
                for d in self.internal_domains.split(",") if d.strip()}

    @property
    def freemail_domain_extra_list(self) -> set[str]:
        return {d.strip().lower().lstrip("@")
                for d in self.freemail_domains_extra.split(",") if d.strip()}

    # Outbound mail (clarifications). Defaults piggyback on the intake
    # mailbox account; empty smtp_host = sending disabled.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""       # defaults to imap_user at runtime
    smtp_password: str = ""   # defaults to imap_password at runtime
    # Mail sink (app/mailsink.py): when set, every outbound mail is
    # written as an .eml into this directory INSTEAD of SMTP (relative =
    # under RAW_STORE_PATH). Empty = off. The demo box uses it; the
    # reviewer sees it as 'Postausgang'.
    mail_sink_dir: str = ""
    # From address of sunk mail (the Postausgang shows it). Empty = the
    # SMTP/IMAP account as before — a demo box sets a fictional one so
    # the recorded demo never shows the real mailbox address.
    mail_sink_from: str = ""
    # Shadow operation (pilot weeks 2-3): the system drafts while the
    # staff keep their old process. FORCES the mail sink — no mail can
    # leave, even with SMTP_HOST set (default directory 'outbox' when
    # MAIL_SINK_DIR is empty) — and shows a banner in the UI. Staff log
    # in with links from `python -m scripts.login_link`.
    shadow_mode: bool = False

    # Clarification policy (ratified 2026-07-21)
    clarification_max_rounds: int = 2
    clarification_expiry_days: int = 5

    # Pricing guards (ratified 2026-07-22; per-deployment knobs later).
    # margin_floor_pct is the DEFAULT floor — floor_margin price rules
    # override it per customer/family (most specific wins).
    margin_floor_pct: float = 15.0
    discount_alert_pct: float = 20.0
    # Discount-history anomaly: the line's effective discount vs the same
    # customer's last N sent quotes (same article, else Rabattgruppe,
    # else family, else all articles); alert beyond this many points.
    discount_history_alert_pp: float = 3.0
    discount_history_window: int = 3
    # ERP handover file column spec (JSON, see config/erp_export.example.
    # json); empty = the built-in German default layout
    erp_export_config: str = ""

    # Review UI auth: passwordless magic links. The allowlist IS the lock —
    # only these addresses can request a login link. Empty = auth endpoints
    # refuse everyone (safe default).
    secret_key: str = ""
    reviewer_emails: str = ""          # comma-separated allowlist
    base_url: str = "http://localhost:8000"
    magic_link_minutes: int = 15
    session_days: int = 7

    @property
    def reviewer_allowlist(self) -> set[str]:
        return {e.strip().lower() for e in self.reviewer_emails.split(",")
                if e.strip()}

    # Follow-up cadence in days after quote send (brief default 3/5/12/20)
    followup_cadence_days: str = "3,5,12,20"

    @property
    def followup_cadence(self) -> list[int]:
        return [int(d) for d in self.followup_cadence_days.split(",")
                if d.strip()]

    # Who each cadence day is for, position by position:
    # D3 internal reminder to the salesperson, D5 + D12 customer touches
    # (human-approved templates), D20 internal escalation.
    # Kinds: reminder | customer | escalation.
    followup_cadence_kinds: str = "reminder,customer,customer,escalation"
    # Vertriebsleiter address for the D20 escalation. Empty = in-app only.
    escalation_email: str = ""
    # days after the last touch without a recorded outcome before a sent
    # quote shows as 'Ergebnis fehlt' in the inbox
    outcome_grace_days: int = 10
    # KPI: follow-up coverage counts sent quotes above this net value;
    # the window closes when the FIRST CUSTOMER touch is due. That day is
    # DERIVED from the cadence above (first 'customer' entry — D5 under
    # the default cadence), so the KPI can never drift from what the
    # scheduler actually does. The setting is an explicit OVERRIDE only;
    # empty = derived.
    kpi_followup_min_value_eur: int = 2000
    kpi_followup_first_customer_touch_day: int | None = None

    # Tender radar (M12 step T1, ratified 2026-08-01). Empty tender_sources
    # = radar dormant — same deliberate-activation pattern as IMAP/LLM.
    tender_sources: str = ""            # comma list: ted,doee,kerndaten
    tender_countries: str = "AT,DE"     # TED buyer-country scope
    tender_cpv_families: str = "4212,4213,4416"
    tender_relevance_threshold: float = 0.5
    # re-scan window per daily poll: 3 gives every publication day three
    # attempts across the chain — a single bad day never becomes a
    # permanent gap (ingest is idempotent, re-covering is free)
    tender_poll_days_back: int = 3
    # S7a: the Kerndaten successor (AT switches to eForms 2026-10-01).
    # Empty = dormant; point at the open-data listing when the channel
    # goes live and add 'at_eforms' to TENDER_SOURCES.
    tender_at_eforms_index: str = ""
    # S7d: DSGVO retention window for personal content (months);
    # aggregates and audit structure survive the scrub
    retention_months: int = 24
    # E2: a Nachweis expiring within this many days reads 'läuft bald
    # ab' (evidence list, GET /evidence, the daily chain's summary) —
    # long enough to cover a re-audit before the next tender needs it
    evidence_expiry_warn_days: int = 60

    # Error reporting (app/observability.py): empty DSN = dormant, the
    # SDK is never imported. EU-region project (*.de.sentry.io).
    sentry_dsn: str = ""
    sentry_environment: str = "production"

    @property
    def tender_source_list(self) -> list[str]:
        return [s.strip() for s in self.tender_sources.split(",") if s.strip()]

    @property
    def tender_country_list(self) -> list[str]:
        return [c.strip().upper() for c in self.tender_countries.split(",")
                if c.strip()]

    @property
    def tender_cpv_family_list(self) -> list[str]:
        return [c.strip() for c in self.tender_cpv_families.split(",")
                if c.strip()]

    # Quote PDF letterhead — per-customer identity at onboarding; dev
    # placeholders until then.
    company_name: str = "Ihr Großhandel GmbH"
    company_address: str = "Musterstraße 1 · 4020 Linz"
    # validity is printed from quote_validity_days ("Angebot gültig
    # bis ..."), so the footer no longer names a day count of its own
    company_footer: str = ("Es gelten unsere allgemeinen Verkaufs- und "
                           "Lieferbedingungen. Angebot freibleibend.")
    # Quote PDF branding (M6). Placeholders are deliberately demo-ish —
    # every pilot sets its own at onboarding.
    company_logo_path: str = ""        # PNG/JPG; empty = text letterhead
    quote_validity_days: int = 30
    quote_payment_terms: str = "Zahlbar innerhalb von 30 Tagen netto (DEMO)."
    quote_delivery_terms: str = ("Lieferung ab Lager, zzgl. Fracht und "
                                 "Verpackung (DEMO).")
    # English edition: the printed texts an 'en' customer's quote PDF
    # carries (app.customer_language). Empty = the German text above is
    # printed — never a blank the customer would read as 'no terms';
    # '-' omits the line like the German setting.
    company_footer_en: str = ""
    quote_payment_terms_en: str = ""
    quote_delivery_terms_en: str = ""
    # page-footer lines, '|'-separated (bank, UID, Firmenbuch, ...)
    company_footer_lines: str = (
        "Ihr Großhandel GmbH · Musterstraße 1 · 4020 Linz (DEMO)|"
        "UID ATU00000000 · FN 000000a · IBAN AT00 0000 0000 0000 0000 (DEMO)")

    @property
    def company_footer_line_list(self) -> list[str]:
        return [line.strip() for line in self.company_footer_lines.split("|")
                if line.strip() and line.strip() != OMIT]


# env_ignore_empty: an EMPTY value means the code default, so an empty
# QUOTE_PAYMENT_TERMS= can no longer switch a printed line off (it would
# print the DEMO default). A printed text setting set to '-' is omitted.
OMIT = "-"


def printed(value: str | None) -> str:
    """The text to print for a letterhead/terms setting ('' = omit)."""
    text = (value or "").strip()
    return "" if text == OMIT else text


settings = Settings()

# Security Policy

## Security Architecture Summary

Supplier OS is designed as a single-tenant internal application with defense-in-depth across its HTTP, storage, and ingestion boundaries:

- **Authentication & Sessions:** Passwordless allowlisted magic links (`app/auth.py`) with single-use token enforcement (Redis-backed with in-process fallback), Redis-backed atomic per-email/IP rate limiting (`app/routes/auth.py`), and signed `HttpOnly` / `SameSite=lax` session cookies (`Secure` under HTTPS).
- **HTTP Hardening:** Defensive response headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, and `Strict-Transport-Security` under HTTPS), HTTPS `Origin` CSRF validation on state-changing requests, and `X-Request-ID` log correlation (`app/main.py`).
- **Untrusted Input & File Handling:** Zero-dependency `expat` DTD/XXE guard (`app/tenders/safexml.py`), streaming download byte caps and ZIP decompression-bomb budgets (`app/tenders/documents.py`), content-sniffed inline attachment allowlisting (no inline HTML/SVG), path-containment checks on SPA static serving, and rollback-safe raw-store cleanup (`app/rawstore.py`).
- **Privacy & PII Hygiene:** Automated GDPR retention scrubbing and Art. 17 erasure (`app/redaction.py`), plus recursive PII/token scrubbing in structured logs (`app/logging_config.py`) and optional Sentry events (`app/observability.py`).

## Reporting a Vulnerability

If you discover a security vulnerability in this repository, please **do not** open a public issue. Instead, report it privately via **GitHub Security Advisories** (the repository's **Security -> Advisories -> Report a vulnerability** tab) with:

- A clear description of the issue and potential impact
- Steps to reproduce or a minimal proof of concept
- Any suggested remediation

Reports will be acknowledged and addressed promptly.

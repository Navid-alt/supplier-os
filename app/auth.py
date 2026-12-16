"""Passwordless auth for the review UI: magic links + signed session
cookies. The configured allowlist IS the entire lock — no passwords, no
accounts, nothing to phish or store. The signed-in address becomes the
ACTOR on every state transition, which is what makes the human gate's
audit trail real.

Replaces the Session-3 dev-grade approval doorknob."""

import logging
import time
import uuid

from fastapi import Depends, HTTPException, Request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import settings

logger = logging.getLogger(__name__)

SESSION_COOKIE = "supplier_os_session"
_LOGIN_SALT = "magic-link"
_SESSION_SALT = "session"


def _serializer(salt: str) -> URLSafeTimedSerializer:
    if not settings.secret_key:
        raise HTTPException(503, "auth not configured (SECRET_KEY missing)")
    return URLSafeTimedSerializer(settings.secret_key, salt=salt)


def is_allowed(email: str) -> bool:
    return email.strip().lower() in settings.reviewer_allowlist


def make_login_token(email: str) -> str:
    # the jti makes the link SINGLE-USE (see _consume): a magic link
    # travels in a URL and therefore lands in access logs, browser
    # history and any referrer — without it, anyone who saw the link
    # could log in over and over for the whole validity window
    return _serializer(_LOGIN_SALT).dumps(
        {"e": email.strip().lower(), "j": uuid.uuid4().hex})


def login_url(email: str, base_url: str | None = None) -> str:
    """The magic-link URL — mailed by /auth/request-link, printed by
    scripts.login_link. The caller has checked the allowlist."""
    base = (base_url or settings.base_url).rstrip("/")
    return f"{base}/auth/callback?token={make_login_token(email)}"


_USED_LOCAL: dict = {}


def _consume(jti: str) -> bool:
    """True the FIRST time a token id is presented, False after.

    Redis when reachable (survives an api restart, shared across
    workers); an in-process fallback otherwise, mirroring the login
    rate limiter's stated 'in-memory per process is enough at
    single-tenant scale'. A Redis outage must never lock the reviewer
    out of their own system, so the fallback degrades to the old
    behavior rather than refusing the login."""
    ttl = max(60, settings.magic_link_minutes * 60)
    try:
        from app.workers.queue import redis_conn
        return bool(redis_conn.set(f"magiclink:{jti}", "1",
                                   nx=True, ex=ttl))
    except Exception as exc:
        logger.warning(
            "auth: Redis magic-link store unavailable (%s); falling back to "
            "in-process single-use map",
            type(exc).__name__,
        )
        now = time.time()
        for old in [k for k, expiry in _USED_LOCAL.items() if expiry < now]:
            del _USED_LOCAL[old]
        if jti in _USED_LOCAL:
            return False
        _USED_LOCAL[jti] = now + ttl
        return True


def redeem_login_token(token: str) -> str | None:
    try:
        payload = _serializer(_LOGIN_SALT).loads(
            token, max_age=settings.magic_link_minutes * 60)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(payload, dict):
        return None                       # pre-jti token shape
    email, jti = payload.get("e"), payload.get("j")
    if not email or not jti or not _consume(jti):
        return None
    return email if is_allowed(email) else None  # allowlist re-checked


def make_session_token(email: str) -> str:
    return _serializer(_SESSION_SALT).dumps(email)


def session_email(request: Request) -> str | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    try:
        email = _serializer(_SESSION_SALT).loads(
            token, max_age=settings.session_days * 86400)
    except (BadSignature, SignatureExpired):
        return None
    return email if is_allowed(email) else None


def require_reviewer(request: Request) -> str:
    """FastAPI dependency: the logged-in reviewer's email — the human
    actor for everything they do."""
    email = session_email(request)
    if email is None:
        raise HTTPException(401, "Anmeldung erforderlich")
    return email


ReviewerDep = Depends(require_reviewer)

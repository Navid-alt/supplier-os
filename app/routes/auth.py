"""Passwordless magic-link auth routes and Redis-backed request rate limiter."""

import hashlib
import logging
import threading
import time as time_module

from fastapi import APIRouter, BackgroundTasks, Body, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from redis.exceptions import RedisError

from app import auth, mailer
from app.config import settings
from app.mailer import MailerNotConfigured
from app.response_schemas import StatusAckResponse, WhoAmIResponse
from app.schemas import LoginLinkRequest

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

_LINK_REQUESTS: dict[tuple[str, str], list[float]] = {}
_LINK_LOCK = threading.Lock()
_LINK_LIMIT = 5       # per address+IP per window
_LINK_WINDOW = 900    # 15 minutes
_LINK_ACK = {
    "status": "Wenn die Adresse berechtigt ist, wurde ein "
              "Anmelde-Link versendet."
}

# Atomic fixed-window counter with self-healing TTL so a crash between INCR
# and EXPIRE (or a pre-existing TTL-less key) can never lock an address forever.
_RATE_LIMIT_LUA = (
    "local c = redis.call('INCR', KEYS[1]) "
    "if c == 1 or redis.call('TTL', KEYS[1]) == -1 then "
    "  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1])) "
    "end "
    "return c"
)


def _rate_limit_redis():
    from app.workers.queue import redis_conn
    return redis_conn


def _rate_limit_key(email: str, client_ip: str) -> str:
    digest = hashlib.sha256(f"{email}\x00{client_ip}".encode()).hexdigest()[:24]
    return f"auth:link_rl:{digest}"


def _allow_link_request_local(email: str, client_ip: str) -> bool:
    key = (email, client_ip)
    now = time_module.monotonic()
    with _LINK_LOCK:
        window = [t for t in _LINK_REQUESTS.get(key, []) if now - t < _LINK_WINDOW]
        if len(window) >= _LINK_LIMIT:
            return False
        window.append(now)
        _LINK_REQUESTS[key] = window
        if len(_LINK_REQUESTS) > 1000:
            for stale in [k for k, v in _LINK_REQUESTS.items()
                          if not v or now - v[-1] >= _LINK_WINDOW]:
                del _LINK_REQUESTS[stale]
            while len(_LINK_REQUESTS) > 1000:
                del _LINK_REQUESTS[next(iter(_LINK_REQUESTS))]
        return True


def _allow_link_request(email: str, client_ip: str) -> bool:
    """True when the request is within the rate limit, False when throttled.

    Uses Redis so quota survives restarts and is shared across API workers;
    degrades to the bounded in-memory sliding window if Redis is unreachable.
    """
    key = _rate_limit_key(email, client_ip)
    try:
        count = int(_rate_limit_redis().eval(_RATE_LIMIT_LUA, 1, key, _LINK_WINDOW))
        return count <= _LINK_LIMIT
    except (RedisError, OSError) as exc:
        logger.warning(
            "auth: Redis rate limiter unavailable (%s), using local fallback",
            type(exc).__name__,
        )
        return _allow_link_request_local(email, client_ip)


def _send_link_task(email: str, link: str) -> None:
    try:
        mailer.send_magic_link(email, link)
    except MailerNotConfigured:
        # dev without SMTP: loud in the log, silent to the caller — a
        # different response here would reveal allowlist membership
        logger.warning(
            "auth: magic link for %s NOT sent — SMTP_HOST fehlt", email
        )


@router.post("/request-link", response_model=StatusAckResponse)
def request_link(request: Request, background: BackgroundTasks,
                 payload: LoginLinkRequest = Body(default_factory=LoginLinkRequest)):
    """Always answers identically — an attacker learns nothing about
    which addresses are on the allowlist. Rate-limited (per address+IP)."""
    email = payload.email.strip().lower()
    client_ip = request.client.host if request.client else "?"
    if not _allow_link_request(email, client_ip):
        return _LINK_ACK
    if auth.is_allowed(email):
        link = auth.login_url(email)
        # SMTP runs in a background task so response timing and mailer
        # failures never reveal allowlist membership
        background.add_task(_send_link_task, email, link)
    return _LINK_ACK


@router.get("/callback")
def auth_callback(token: str, lang: str | None = None):
    email = auth.redeem_login_token(token)
    if email is None:
        raise HTTPException(
            401, "Link ungültig oder abgelaufen — bitte neu anfordern"
        )
    target = f"/?lang={lang}" if lang in ("de", "en") else "/"
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(
        auth.SESSION_COOKIE,
        auth.make_session_token(email),
        max_age=settings.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=settings.base_url.startswith("https"),
    )
    return response


@router.get("/me", response_model=WhoAmIResponse)
def whoami(request: Request):
    return {"email": auth.session_email(request)}


@router.post("/logout", response_model=StatusAckResponse)
def logout():
    """Returns JSONResponse directly so delete_cookie attaches cleanly."""
    response = JSONResponse({"status": "abgemeldet"})
    response.delete_cookie(auth.SESSION_COOKIE)
    return response

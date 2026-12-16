"""Auth guarantees: the allowlist is the lock, tokens expire and can't be
forged, endpoints are closed without a session, the login endpoint leaks
nothing about who is on the list. No DB needed except where noted."""

import pytest
from fastapi.testclient import TestClient

import app.mailer as mailer_mod
from app import auth
from app.config import settings
from app.main import app


@pytest.fixture()
def authed(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails",
                        "chef@example.com, zweiter@example.com")
    return TestClient(app)


def test_allowlist_is_the_lock(authed):
    assert auth.is_allowed("chef@example.com")
    assert auth.is_allowed("CHEF@example.com")      # case-insensitive
    assert not auth.is_allowed("fremd@example.com")


def test_login_endpoint_reveals_nothing(authed, monkeypatch):
    sent = []
    monkeypatch.setattr(mailer_mod, "send_magic_link",
                        lambda to, link: sent.append((to, link)))
    monkeypatch.setattr("app.mailer.send_magic_link",
                        lambda to, link: sent.append((to, link)))
    r_known = authed.post("/auth/request-link",
                          json={"email": "chef@example.com"})
    r_unknown = authed.post("/auth/request-link",
                            json={"email": "fremd@example.com"})
    # identical responses — no enumeration
    assert r_known.status_code == r_unknown.status_code == 200
    assert r_known.json() == r_unknown.json()
    assert len(sent) == 1 and sent[0][0] == "chef@example.com"


def test_token_roundtrip_and_tamper(authed):
    token = auth.make_login_token("chef@example.com")
    assert auth.redeem_login_token(token) == "chef@example.com"
    assert auth.redeem_login_token(token + "x") is None      # forged
    assert auth.redeem_login_token("gibberish") is None


def test_token_for_delisted_address_is_dead(authed, monkeypatch):
    """Removing someone from the allowlist kills even their valid links."""
    token = auth.make_login_token("zweiter@example.com")
    monkeypatch.setattr(settings, "reviewer_emails", "chef@example.com")
    assert auth.redeem_login_token(token) is None


def test_callback_sets_session_cookie(authed):
    token = auth.make_login_token("chef@example.com")
    r = authed.get(f"/auth/callback?token={token}", follow_redirects=False)
    assert r.status_code == 303
    assert auth.SESSION_COOKIE in r.cookies
    r2 = authed.get("/auth/me")
    assert r2.json() == {"email": "chef@example.com"}


def test_bad_callback_rejected(authed):
    assert authed.get("/auth/callback?token=zzz").status_code == 401


def test_api_is_closed_without_session(authed):
    assert authed.get("/inquiries").status_code == 401
    assert authed.post(
        "/inquiries/00000000-0000-0000-0000-000000000000/approve"
    ).status_code == 401
    assert authed.get("/health").status_code == 200   # ops stays open


def test_logout(authed):
    token = auth.make_login_token("chef@example.com")
    authed.get(f"/auth/callback?token={token}", follow_redirects=False)
    authed.post("/auth/logout")
    authed.cookies.clear()
    assert authed.get("/auth/me").json() == {"email": None}


def test_spa_catchall_cannot_escape_ui_dist(authed):
    """The catch-all receives percent-DECODED paths, so "%2e%2e/%2e%2e/.env"
    arrives as "../../.env". Without a containment check it served .env —
    SECRET_KEY, LLM_API_KEY and the IMAP password — to anyone, unauthenticated.
    """
    for path in ("/%2e%2e/%2e%2e/.env",
                 "/%2e%2e%2f%2e%2e%2f.env",
                 "/..%2f..%2f.env",
                 "/%2e%2e/%2e%2e/app/config.py",
                 "/..%5c..%5c.env"):
        body = authed.get(path).text
        assert "SECRET_KEY" not in body
        assert "LLM_API_KEY" not in body
        assert "pydantic_settings" not in body


def test_magic_link_is_single_use(monkeypatch):
    """A magic link travels in a URL, so it lands in access logs,
    browser history and any referrer. It used to stay valid for the
    whole window, letting anyone who saw it log in repeatedly."""
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", "chef@example.com")

    token = auth.make_login_token("chef@example.com")
    assert auth.redeem_login_token(token) == "chef@example.com"
    assert auth.redeem_login_token(token) is None      # replay refused

    # a fresh link still works — only the used id is burned
    assert auth.redeem_login_token(
        auth.make_login_token("chef@example.com")) == "chef@example.com"


def test_magic_link_still_works_without_redis(monkeypatch):
    """A Redis outage must never lock the reviewer out of their own
    system: the guard degrades to an in-process set."""
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", "chef@example.com")

    import app.workers.queue as queue_module

    class DeadRedis:
        def set(self, *a, **k):
            raise ConnectionError("redis down")

    monkeypatch.setattr(queue_module, "redis_conn", DeadRedis())
    token = auth.make_login_token("chef@example.com")
    assert auth.redeem_login_token(token) == "chef@example.com"
    assert auth.redeem_login_token(token) is None      # still single-use


def test_callback_carries_the_interface_language(authed):
    """?lang= on the login link survives the redirect (the UI keeps it
    per browser); anything but de/en is dropped, never echoed."""
    for lang, target in (("en", "/?lang=en"), ("de", "/?lang=de"),
                         ("fr", "/"), ("en%22%3E", "/"), (None, "/")):
        token = auth.make_login_token("chef@example.com")
        suffix = f"&lang={lang}" if lang else ""
        r = authed.get(f"/auth/callback?token={token}{suffix}",
                       follow_redirects=False)
        assert r.status_code == 303, lang
        assert r.headers["location"] == target, lang


def _cleanup_rate_limit_keys(*keys: str) -> None:
    import app.routes.auth as auth_routes

    auth_routes._LINK_REQUESTS.clear()
    try:
        conn = auth_routes._rate_limit_redis()
        if keys:
            conn.delete(*keys)
    except Exception:
        pass


def test_request_link_rate_limits_via_redis_and_isolates_ips(
        authed, monkeypatch):
    import uuid

    from redis.exceptions import RedisError

    import app.routes.auth as auth_routes

    email = f"rl-{uuid.uuid4().hex[:8]}@example.com"
    monkeypatch.setattr(settings, "reviewer_emails", email)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(mailer_mod, "send_magic_link",
                        lambda to, link: sent.append((to, link)))

    key_testclient = auth_routes._rate_limit_key(email, "testclient")
    key_other_ip = auth_routes._rate_limit_key(email, "10.0.0.9")
    key_self_heal = auth_routes._rate_limit_key(email, "10.0.0.10")
    auth_routes._LINK_REQUESTS.clear()
    try:
        for _ in range(auth_routes._LINK_LIMIT):
            r = authed.post("/auth/request-link", json={"email": email})
            assert r.status_code == 200
        # 6th request is silently throttled with the identical anti-enumeration ACK
        r_over = authed.post("/auth/request-link", json={"email": email})
        assert r_over.status_code == 200
        assert r_over.json() == auth_routes._LINK_ACK
        assert len(sent) == auth_routes._LINK_LIMIT

        # A distinct IP for the same address still has its own budget
        assert auth_routes._allow_link_request(email, "10.0.0.9") is True

        # Verify real Redis path ran (no silent fallback) and TTL is set + self-heals
        conn = auth_routes._rate_limit_redis()
        try:
            conn.ping()
            redis_up = True
        except (RedisError, OSError):
            redis_up = False
        if redis_up:
            assert not auth_routes._LINK_REQUESTS
            ttl = conn.ttl(key_testclient)
            assert 0 < ttl <= auth_routes._LINK_WINDOW
            # Pre-existing TTL-less key self-heals on next increment
            conn.set(key_self_heal, "1")
            assert conn.ttl(key_self_heal) == -1
            assert auth_routes._allow_link_request(email, "10.0.0.10") is True
            healed_ttl = conn.ttl(key_self_heal)
            assert 0 < healed_ttl <= auth_routes._LINK_WINDOW
    finally:
        _cleanup_rate_limit_keys(key_testclient, key_other_ip, key_self_heal)


def test_request_link_rate_limiter_falls_back_when_redis_down(
        authed, monkeypatch, caplog):
    import uuid

    import app.routes.auth as auth_routes

    class DeadRedis:
        def eval(self, *args, **kwargs):
            raise ConnectionError("redis down")

    email = f"rl-fallback-{uuid.uuid4().hex[:8]}@example.com"
    monkeypatch.setattr(settings, "reviewer_emails", email)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(mailer_mod, "send_magic_link",
                        lambda to, link: sent.append((to, link)))
    monkeypatch.setattr(auth_routes, "_rate_limit_redis", lambda: DeadRedis())
    auth_routes._LINK_REQUESTS.clear()
    try:
        with caplog.at_level("WARNING"):
            for _ in range(auth_routes._LINK_LIMIT):
                r = authed.post("/auth/request-link", json={"email": email})
                assert r.status_code == 200
            r_over = authed.post("/auth/request-link", json={"email": email})
            assert r_over.status_code == 200
            assert r_over.json() == auth_routes._LINK_ACK
        assert len(sent) == auth_routes._LINK_LIMIT
        assert "local fallback" in caplog.text
    finally:
        auth_routes._LINK_REQUESTS.clear()

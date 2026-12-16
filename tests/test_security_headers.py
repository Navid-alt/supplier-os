"""Tests for defensive HTTP security headers middleware in app/main.py."""

from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


def _assert_baseline_headers(response) -> None:
    assert response.headers.get("X-Content-Type-Options") == "nosniff"
    assert response.headers.get("X-Frame-Options") == "DENY"
    assert (
        response.headers.get("Referrer-Policy")
        == "strict-origin-when-cross-origin"
    )
    assert (
        response.headers.get("Permissions-Policy")
        == "camera=(), microphone=(), geolocation=()"
    )
    assert response.headers.get("X-Request-ID")


def test_security_headers_present_on_ok_and_error_responses(monkeypatch):
    monkeypatch.setattr(settings, "base_url", "http://localhost:8000")
    client = TestClient(app)

    ok = client.get("/health")
    assert ok.status_code == 200
    _assert_baseline_headers(ok)
    assert "Strict-Transport-Security" not in ok.headers

    unauth = client.get("/inquiries")
    assert unauth.status_code == 401
    _assert_baseline_headers(unauth)
    assert "Strict-Transport-Security" not in unauth.headers


def test_hsts_and_csrf_rejection_carry_security_headers_under_https(
    monkeypatch,
):
    monkeypatch.setattr(settings, "base_url", "https://quotes.example.at")
    client = TestClient(app)

    ok = client.get("/health")
    assert ok.status_code == 200
    _assert_baseline_headers(ok)
    assert (
        ok.headers.get("Strict-Transport-Security")
        == "max-age=31536000; includeSubDomains"
    )

    csrf = client.post(
        "/auth/logout", headers={"Origin": "https://evil.example"}
    )
    assert csrf.status_code == 403
    _assert_baseline_headers(csrf)
    assert (
        csrf.headers.get("Strict-Transport-Security")
        == "max-age=31536000; includeSubDomains"
    )

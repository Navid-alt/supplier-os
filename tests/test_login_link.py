"""scripts.login_link: a one-time magic link printed for an allowlisted
reviewer — same signed-token machinery, single-use preserved, anyone
outside the allowlist refused. No DB needed."""

from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.config import settings
from app.main import app
from scripts.login_link import main

REVIEWER = "chef@example.com"


@pytest.fixture()
def configured(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(settings, "base_url", "http://localhost:8000")


def printed_link(capsys) -> str:
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1
    return out[0]


def test_prints_a_single_use_link_for_a_reviewer(configured, capsys):
    assert main(["CHEF@example.com"]) == 0
    link = printed_link(capsys)
    assert link.startswith("http://localhost:8000/auth/callback?token=")
    token = parse_qs(urlparse(link).query)["token"][0]

    client = TestClient(app)
    first = client.get(f"/auth/callback?token={token}",
                       follow_redirects=False)
    assert first.status_code == 303
    assert auth.SESSION_COOKIE in first.cookies
    again = TestClient(app).get(f"/auth/callback?token={token}",
                                follow_redirects=False)
    assert again.status_code == 401             # single-use preserved


def test_base_url_option(configured, capsys):
    assert main([REVIEWER, "--base-url", "https://demo.example/"]) == 0
    assert printed_link(capsys).startswith(
        "https://demo.example/auth/callback?token=")
    assert main([REVIEWER, "--base-url", "javascript:alert(1)"]) == 2
    assert capsys.readouterr().out == ""


def test_refuses_addresses_outside_the_allowlist(configured, capsys):
    assert main(["fremd@example.com"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "REVIEWER_EMAILS" in captured.err


def test_refuses_without_secret_key(configured, monkeypatch, capsys):
    monkeypatch.setattr(settings, "secret_key", "")
    assert main([REVIEWER]) == 2
    assert capsys.readouterr().out == ""

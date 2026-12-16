"""E2: the evidence library kept current — one status vocabulary
(gültig / läuft bald ab / abgelaufen / noch nicht gültig / ersetzt) for
the CLI list, GET /evidence, the Nachweise page and the daily chain's
summary."""

import pathlib
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.auth import SESSION_COOKIE, make_session_token
from app.config import settings
from app.db import SessionLocal, engine
from app.models import EvidenceItem
from app.tenders.evidence_status import (
    ABGELAUFEN,
    BALD,
    ERSETZT,
    GUELTIG,
    NOCH_NICHT,
    expiring_summary,
    library_overview,
    summary_lines,
    validity_status,
)

NOW = datetime(2026, 9, 25, 8, 0, tzinfo=timezone.utc)
MARK = "e2test"
REVIEWER = "chef@example.com"

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

db = pytest.mark.skipif(not DB, reason="no database reachable")


def _item(**kw):
    return EvidenceItem(kind=kw.pop("kind", "zertifikat"),
                        title=kw.pop("title", "ISO 9001"),
                        attributes={}, **kw)


# ------------------------------------------------------------- pure

@pytest.mark.parametrize("item, expected", [
    (_item(valid_until=NOW - timedelta(days=1)), ABGELAUFEN),
    (_item(valid_until=NOW + timedelta(days=30)), BALD),
    (_item(valid_until=NOW + timedelta(days=400)), GUELTIG),
    (_item(valid_from=NOW + timedelta(days=3)), NOCH_NICHT),
    (_item(), GUELTIG),
    (_item(issued_at=NOW - timedelta(days=100)), GUELTIG),
])
def test_status_vocabulary(item, expected):
    status, detail = validity_status(item, NOW, 60)
    assert status == expected and detail


def test_replaced_is_history_whatever_its_dates_say():
    expired = _item(valid_until=NOW - timedelta(days=5))
    assert validity_status(expired, NOW, 60, replaced=True)[0] == ERSETZT


def test_undated_extract_reports_its_age():
    status, detail = validity_status(
        _item(issued_at=NOW - timedelta(days=100)), NOW, 60)
    assert "vor 100 Tag" in detail


def test_quiet_library_logs_nothing():
    assert summary_lines({"soon_days": 60, "abgelaufen": [],
                          "laeuft_bald_ab": [],
                          "noch_nicht_gueltig": []}) == []


# ------------------------------------------------------------- DB

@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    # renewals point at their predecessors: drop the newest first
    for _ in range(3):
        s.query(EvidenceItem).filter(
            EvidenceItem.title.like(f"{MARK}%"),
            EvidenceItem.id.not_in(
                s.query(EvidenceItem.replaces).filter(
                    EvidenceItem.replaces.is_not(None)))).delete(
            synchronize_session=False)
    s.commit()
    s.close()


def _mine(entries):
    return [e for e in entries if e["title"].startswith(MARK)]


def _library(session, tmp_path):
    old = EvidenceItem(kind="zertifikat", title=f"{MARK} ISO alt",
                       attributes={}, valid_until=NOW - timedelta(days=3))
    session.add(old)
    session.flush()
    session.add_all([
        EvidenceItem(kind="zertifikat", title=f"{MARK} ISO neu",
                     attributes={}, replaces=old.id,
                     valid_until=NOW + timedelta(days=20),
                     file_path=str(tmp_path / "fehlt.pdf")),
        EvidenceItem(kind="versicherung", title=f"{MARK} Haftpflicht",
                     attributes={"deckung_eur": 5_000_000},
                     valid_until=NOW - timedelta(days=1)),
        EvidenceItem(kind="referenz", title=f"{MARK} Klappen",
                     attributes={"families": ["absperrklappe"]},
                     contact_person="Frau Beispiel",
                     notes="privat"),
    ])
    session.commit()
    return old


@db
def test_overview_orders_urgent_first_and_keeps_personal_data_out(
        session, tmp_path):
    old = _library(session, tmp_path)
    overview = library_overview(session, now=NOW, soon_days=60)
    mine = _mine(overview["items"])
    assert [e["status"] for e in mine] == [ABGELAUFEN, BALD, GUELTIG,
                                           ERSETZT]
    renewed = next(e for e in mine if e["title"].endswith("ISO neu"))
    assert renewed["file_present"] is False       # a future package gap
    assert renewed["replaces"] == str(old.id)
    history = next(e for e in mine if e["status"] == ERSETZT)
    assert history["replaced_by"] == renewed["id"]
    reference = next(e for e in mine if e["kind"] == "referenz")
    assert reference["has_contact"] is True
    assert "Frau Beispiel" not in str(overview)
    assert "privat" not in str(overview)
    without_history = library_overview(session, now=NOW, soon_days=60,
                                       include_replaced=False)
    assert ERSETZT not in {e["status"] for e in
                           _mine(without_history["items"])}


@db
def test_expiring_summary_is_the_chain_hook(session, tmp_path):
    _library(session, tmp_path)
    summary = expiring_summary(session, now=NOW, soon_days=60)
    assert [e["title"] for e in _mine(summary["abgelaufen"])] == \
        [f"{MARK} Haftpflicht"]          # the replaced ISO is NOT a warning
    assert [e["title"] for e in _mine(summary["laeuft_bald_ab"])] == \
        [f"{MARK} ISO neu"]
    lines = [line for line in summary_lines(summary) if MARK in line]
    assert len(lines) == 2 and all(line.startswith("Nachweis ")
                                   for line in lines)
    narrow = expiring_summary(session, now=NOW, soon_days=10)
    assert not _mine(narrow["laeuft_bald_ab"])


@db
def test_api_is_reviewer_only_and_returns_statuses(session, tmp_path,
                                                   monkeypatch):
    _library(session, tmp_path)
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    from app.main import app
    assert TestClient(app).get("/evidence").status_code == 401
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
    body = client.get("/evidence?soon_days=99999").json()
    assert body["soon_days"] == 3650            # clamped
    statuses = {e["title"]: e["status"] for e in _mine(body["items"])}
    assert statuses[f"{MARK} Haftpflicht"] == ABGELAUFEN
    current_only = client.get("/evidence?include_replaced=false").json()
    assert ERSETZT not in {e["status"] for e in _mine(current_only["items"])}


@db
def test_cli_list_prints_the_status(session, tmp_path):
    _library(session, tmp_path)
    import os
    root = pathlib.Path(__file__).parent.parent
    result = subprocess.run(
        [sys.executable, "-m", "scripts.evidence", "list", "--all",
         "--soon-days", "3650"],
        cwd=root, capture_output=True, text=True, encoding="utf-8",
        # a Windows child writes its console codepage otherwise
        env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert result.returncode == 0, result.stderr
    mine = [line for line in result.stdout.splitlines() if MARK in line]
    assert any("ERSETZT" in line for line in mine)
    assert any("ABGELAUFEN" in line for line in mine)
    assert any("DATEI FEHLT" in line for line in mine)
    assert "Vorwarnzeit 3650 Tage" in result.stdout
    assert str(uuid.UUID(mine[0].split()[0]))       # ids stay first

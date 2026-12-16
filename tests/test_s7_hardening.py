"""S7 hardening pins: the compose inversion (base file prod-safe by
construction), rawstore path discipline, the redaction review fixes,
rate limiter + CSRF behavior, at_eforms review fixes, chain guard."""

import pathlib
from datetime import datetime, timedelta, timezone

import pytest
import yaml

from app import rawstore
from app.tenders import at_eforms

ROOT = pathlib.Path(__file__).parent.parent


# ------------------------------------------------ compose inversion

def test_base_compose_is_prod_safe_by_construction():
    """Compose UNIONs list fields — an overlay can never remove a port
    or bind mount, so the BASE file must not carry any (review find:
    'ports: []' removed nothing and the customer box exposed 5432 and
    8000, and /code was bind-mounted over the built image)."""
    base = yaml.safe_load((ROOT / "docker-compose.yml").read_text(
        encoding="utf-8"))
    for name, service in base["services"].items():
        assert "ports" not in service, \
            f"{name}: ports belong in docker-compose.override.yml"
        for volume in service.get("volumes", []):
            assert not str(volume).startswith(".:"), \
                f"{name}: source bind mount belongs in the override"
    override = yaml.safe_load(
        (ROOT / "docker-compose.override.yml").read_text(
            encoding="utf-8"))
    assert "ports" in override["services"]["db"]      # dev keeps them
    assert "ports" in override["services"]["api"]
    prod = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text(
        encoding="utf-8"))
    caddy_ports = prod["services"]["caddy"]["ports"]
    assert set(caddy_ports) == {"80:80", "443:443"}


def test_dev_override_publishes_nothing_beyond_loopback():
    """Review find: the override published Redis (no password; RQ
    unpickles job payloads = code execution in the worker) and Postgres
    (dev password) on 0.0.0.0, and the demo launcher runs that override
    on a laptop in hotel / trade-fair Wi-Fi. Every dev port is bound to
    127.0.0.1 AND [::1] (Windows resolves localhost to ::1 first; a
    refused ::1 costs each host client a 2-second connect)."""
    override = yaml.safe_load(
        (ROOT / "docker-compose.override.yml").read_text(encoding="utf-8"))
    for name, service in override["services"].items():
        ports = [str(p) for p in service.get("ports", [])]
        for port in ports:
            assert port.startswith(("127.0.0.1:", "[::1]:")), \
                f"{name}: {port} listens on every interface"
        targets = {p.rsplit(":", 1)[1] for p in ports}
        for target in targets:
            bound = {p.split("]:")[0] + "]" if p.startswith("[")
                     else p.split(":")[0]
                     for p in ports if p.endswith(f":{target}")}
            assert bound == {"127.0.0.1", "[::1]"}, (name, target, bound)
    assert {"db", "redis", "api"} <= {
        name for name, s in override["services"].items() if "ports" in s}


def test_demo_launcher_refuses_network_published_ports():
    """The launcher judges the RENDERED config (a local edit of the
    override counts) and fails closed on a missing host IP."""
    script = (ROOT / "scripts" / "windows" / "start_demo.ps1").read_text(
        encoding="utf-8-sig")
    guard = script.index("config --format json")
    assert guard < script.index('"docker", "compose", "up"')
    assert '@("127.0.0.1", "::1") -notcontains $hostIp' in script


# ------------------------------------------------------ rawstore

def test_relativize_and_resolve_roundtrip(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    target = tmp_path / "tenders" / "ted" / "x.json"
    target.parent.mkdir(parents=True)
    target.write_text("{}")
    ref = rawstore.relativize(target)
    assert ref == "tenders/ted/x.json"          # forward slashes
    assert rawstore.resolve(ref) == target or \
        rawstore.resolve(ref).read_text() == "{}"


def test_resolve_handles_legacy_absolute_and_rooted_refs(
        tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    target = tmp_path / "tenders" / "eforms" / "y.xml"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"<x/>")
    # container-era rooted ref (drive-less absolute on Windows)
    assert rawstore.resolve(
        "/data/raw/tenders/eforms/y.xml").read_bytes() == b"<x/>"
    # host-era absolute ref under a moved root
    assert rawstore.resolve(
        "E:/somewhere/raw_store/tenders/eforms/y.xml"
    ).read_bytes() == b"<x/>"


# ------------------------------------------------------ at_eforms

def test_listing_absolutizes_relative_urls_and_ckan_nesting():
    entries = at_eforms._listing_urls(
        b'["notices/n1.xml"]', "https://data.gv.at/api/index.json")
    assert entries == [("n1.xml",
                        "https://data.gv.at/api/notices/n1.xml")]
    ckan = at_eforms._listing_urls(
        b'{"result": {"results": [{"id": "a", '
        b'"url": "https://x/a.xml"}]}}', "https://x")
    assert ckan == [("a", "https://x/a.xml")]


def test_negative_utc_offset_never_fabricates_time():
    parsed = at_eforms._parse_date_time("2026-08-06-05:00", None)
    assert parsed is not None
    assert parsed.utcoffset() == timedelta(hours=-5)


def test_buyer_resolves_contracting_party_reference():
    xml = b"""<ContractNotice xmlns:cac="urn:c" xmlns:efac="urn:e">
      <cac:ContractingParty><cac:Party>
        <cac:PartyIdentification><ID>ORG-0002</ID>
        </cac:PartyIdentification></cac:Party></cac:ContractingParty>
      <efac:Organization><ID>ORG-0001</ID>
        <Name>Dienstleister GmbH</Name></efac:Organization>
      <efac:Organization><ID>ORG-0002</ID>
        <Name>Stadtwerke Kaufhaus</Name></efac:Organization>
    </ContractNotice>"""
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml)
    assert at_eforms._buyer_name(root) == "Stadtwerke Kaufhaus"


# ------------------------------------------------------ redaction

def test_retention_cutoff_is_real_calendar_months(monkeypatch):
    from app.config import settings
    from app.redaction import _cutoff
    monkeypatch.setattr(settings, "retention_months", 24)
    now = datetime(2026, 3, 31, 12, 0, tzinfo=timezone.utc)
    cutoff = _cutoff(now)
    assert (cutoff.year, cutoff.month) == (2024, 3)
    assert cutoff.day == 31        # clamped to the month's length


def test_scrub_does_not_stamp_on_file_failure(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.config import settings
    from app.redaction import _scrub_inbound
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    locked = tmp_path / "eml" / "x.eml"
    locked.parent.mkdir(parents=True)
    locked.write_text("mail")
    import app.redaction as red
    monkeypatch.setattr(red, "_delete_file", lambda uri: False)
    message = SimpleNamespace(body_text="text", subject="s",
                              sender_email="a@b", raw_uri="eml/x.eml",
                              attachments=[], redacted_at=None)
    ok = _scrub_inbound(message, datetime.now(timezone.utc))
    assert ok is False
    assert message.redacted_at is None      # no false compliance stamp
    assert message.body_text == "text"      # content untouched until
                                            # the file is deletable


def test_outbound_scrub_removes_recipient():
    from types import SimpleNamespace

    from app.redaction import _scrub_outbound
    message = SimpleNamespace(body_text="b", subject="s",
                              recipient="kunde@example.com",
                              redacted_at=None)
    _scrub_outbound(message, datetime.now(timezone.utc))
    assert message.recipient == "entfernt"
    assert message.redacted_at is not None


def _script(name):
    import pathlib
    return (pathlib.Path(__file__).resolve().parent.parent / "scripts"
            / name).read_text(encoding="utf-8")


def test_backup_reads_env_literally_never_sources_it():
    """A .env is a config file, not a shell script. A generated password
    with an unbalanced single quote makes `. ./.env` die mid-file, which
    under `set -e` aborted the whole nightly backup and, before that,
    silently dropped every variable after it (BACKUP_DIR and
    BACKUP_REMOTE among them)."""
    source = _script("backup.sh")
    code = [line for line in source.splitlines()
            if line.strip() and not line.strip().startswith("#")]
    assert not any(". ./.env" in line for line in code)
    assert not any("set -a" in line for line in code)
    assert "while IFS= read -r line" in source
    # and the staging directory is created AFTER .env is read
    assert source.index("done < .env") < source.index('mkdir -p "$BACKUP_DIR"')


def test_env_reader_survives_shell_metacharacters(tmp_path):
    """Runs the reader block LIFTED OUT OF backup.sh (not a copy of it)
    against the exact password shape that breaks `. ./.env`. Skipped
    where no bash exists."""
    import shutil
    import subprocess

    if shutil.which("bash") is None:
        pytest.skip("no bash available")

    source = _script("backup.sh")
    start = source.index("if [ -f .env ]; then")
    end = source.index("fi", source.index("done < .env")) + 2
    reader = source[start:end]

    # newline="\n": a CRLF .env would leave a stray \r inside every
    # value, which is a different bug from the one under test
    (tmp_path / ".env").write_text(
        "# comment\n"
        "IMAP_PASSWORD=Xk9!q'mZ-*p}@\n"
        "BACKUP_DIR=/srv/backups\n"
        'QUOTED="with spaces"\n'
        "not a config line\n", encoding="utf-8", newline="\n")

    script = ("set -euo pipefail\n" + reader + "\n"
              'printf "%s|%s|%s" "$IMAP_PASSWORD" "$BACKUP_DIR" "$QUOTED"\n')
    # newline="" — bash chokes on CRLF ("set: pipefail: invalid option")
    (tmp_path / "probe.sh").write_text(script, encoding="utf-8",
                                       newline="\n")

    # an exported variable beats the .env value (backup.sh contract), so
    # the box's own environment must not reach the probe: in the dev
    # container env_file exports the REAL IMAP_PASSWORD, which then won
    # (and was printed in the assertion diff)
    import os
    env = {k: v for k, v in os.environ.items()
           if k not in ("IMAP_PASSWORD", "BACKUP_DIR", "QUOTED")}
    out = subprocess.run(["bash", "probe.sh"], cwd=tmp_path,
                         capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert out.stdout == "Xk9!q'mZ-*p}@|/srv/backups|with spaces"


def test_restore_verifies_the_dump_before_dropping_the_live_database():
    source = _script("restore.sh")
    assert source.index('gunzip -t "$DUMP"') < \
        source.index('-c "DROP DATABASE IF EXISTS supplier_os"')
    # and the runbook must not tell a prod operator to run bare compose
    assert "docker-compose.prod.yml up -d" in source
    assert "raw_store/ und evidence/" in source


def test_deploy_requires_https_base_url():
    """BASE_URL gates the Secure cookie flag AND the CSRF origin check;
    an http:// value ships session cookies in plaintext with everything
    still appearing to work."""
    source = _script("deploy.sh")
    assert "BASE_URL=https://" in source


def test_consolidation_heals_parsed_uri_and_drive_less_rooted_refs(
        tmp_path, monkeypatch):
    """Two holes in the attachment healing: Path.is_absolute() calls the
    container's '/data/raw/...' relative on Windows (the gap _is_rooted
    exists for), so a host run skipped every old ref; and parsed_uri was
    never healed at all. A ref whose file is missing stays untouched."""
    from types import SimpleNamespace

    from app.config import settings
    from scripts import consolidate_raw_store as consolidate

    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    (tmp_path / "attachments").mkdir()
    (tmp_path / "parsed").mkdir()
    (tmp_path / "attachments" / "lv.xlsx").write_bytes(b"x")
    (tmp_path / "parsed" / "lv.txt").write_text("t")

    message = SimpleNamespace(attachments=[
        {"name": "lv.xlsx", "uri": "/data/raw/attachments/lv.xlsx",
         "parsed_uri": "/data/raw/parsed/lv.txt"},
        {"name": "weg.pdf", "uri": "/data/raw/attachments/weg.pdf"},
    ])

    class FakeSession:
        def execute(self, statement):
            return SimpleNamespace(scalars=lambda: [message])

    assert consolidate._relativize_attachments(FakeSession()) == 1
    healed, missing = message.attachments
    assert healed["uri"] == "attachments/lv.xlsx"
    assert healed["parsed_uri"] == "parsed/lv.txt"
    assert missing["uri"] == "/data/raw/attachments/weg.pdf"   # kept

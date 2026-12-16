"""Demo box (scripts/demo.py, scripts/demo_tender.py): the guards that keep
a demo reset away from real data and real mail, the synchronous job
transport, the DEMO-evidence mark, and the recorded run itself — a
reset+run from the committed recordings reaches the same end state
every time with ZERO live calls, and a second run changes nothing.

The recorded end-to-end test runs the storyline mails whose extraction
text does not depend on a parser version (plain mails, no xlsx/pdf/OCR:
CI installs its own library and Tesseract versions); the full set incl.
the attachments is verified in the container (docs/DEMO.md)."""

import codecs
import shutil
import subprocess
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app.config import settings
from scripts import demo

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

db = pytest.mark.skipif(not DB, reason="no database reachable")
RECORDINGS = demo.DEMO_DIR / "recordings"
# plain mails only: their prompt text is independent of xlsx/pdf/OCR
# library versions (02 Excel, 03 PDF, 04 photo are container-verified)
PLAIN = ["01", "05", "06", "07", "08", "09", "10", "11", "12"]


# ---------------------------------------------------------- data set

def test_demo_mails_are_fictional_and_uniquely_identified():
    files = ([demo.INQUIRY_DIR / s.file for s in demo.STORY]
             + [demo.HISTORY_DIR / h[1] for h in demo.HISTORY]
             + [demo.REPLY_DIR / demo.REPLY_09,
                demo.REPLY_DIR / demo.REPLY_12])
    ids = set()
    from app.intake import forward_origins, parse_eml
    for path in files:
        raw = path.read_bytes()
        mail = parse_eml(raw)
        assert demo.synthetic_address(mail.sender_email), path.name
        for origin in forward_origins(mail.body_text, mail.sender_email):
            assert demo.synthetic_address(origin), path.name
        ids.add(demo.message_id_of(raw))
    assert len(ids) == len(files)
    assert len(demo.STORY) == 12
    # four incomplete: photo (Werkstoff), 'wie letztes Mal', trap, #12
    assert sum(s.rest in ("gap_check", "awaiting_clarification")
               for s in demo.STORY) == 4
    assert demo.STORY[-2].key == "11" and demo.STORY[-1].key == "12"


def test_synthetic_address():
    assert demo.synthetic_address("a@wv-sonnleiten.example.at")
    assert demo.synthetic_address("x@b.example")
    assert demo.synthetic_address("x@example.com")
    assert demo.synthetic_address("x@foo.test")
    assert not demo.synthetic_address("chef@firma.at")
    assert not demo.synthetic_address("x@notexample.at")
    assert not demo.synthetic_address(None)
    assert not demo.synthetic_address("kein-absender")


# ------------------------------------------------------------ guards

def test_environment_guards_name_production_like_boxes(monkeypatch):
    base = settings.database_url.rsplit("/", 1)[0]
    monkeypatch.setattr(settings, "database_url", f"{base}/supplier_prod")
    monkeypatch.setattr(settings, "base_url", "https://angebote.firma.at")
    monkeypatch.setattr(settings, "shadow_mode", True)
    reasons = demo.environment_reasons()
    assert len(reasons) == 3
    monkeypatch.setattr(settings, "database_url", f"{base}/supplier_os")
    monkeypatch.setattr(settings, "base_url", "http://localhost:8000")
    monkeypatch.setattr(settings, "shadow_mode", False)
    assert demo.environment_reasons() == []


def test_no_demo_without_the_mail_sink(monkeypatch, tmp_path):
    """No override: a demo that approves quotes must never reach SMTP."""
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "mail_sink_dir", "")
    monkeypatch.setattr(settings, "shadow_mode", False)
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    with pytest.raises(demo.DemoRefused, match="MAIL_SINK_DIR"):
        demo.require_mail_sink()
    with pytest.raises(demo.DemoRefused):
        demo.cmd_run(force=True)
    monkeypatch.setattr(settings, "mail_sink_dir", "outbox")
    demo.require_mail_sink()


def test_demo_needs_an_llm_configuration(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "recorded")
    monkeypatch.setattr(settings, "llm_recordings_dir", "")
    with pytest.raises(demo.DemoRefused, match="LLM"):
        demo.require_llm()


@db
def test_reset_refuses_real_senders_and_newer_catalogs():
    from app.models import CatalogImportBatch
    from app.state_machine import create_inquiry
    session = SessionLocal()
    try:
        create_inquiry(session, actor="worker:intake",
                       sender_email="einkauf@echter-kunde.at")
        session.add(CatalogImportBatch(
            source_filename="kunde_export.xlsx", active=True,
            created_at=datetime.now(timezone.utc) + timedelta(days=1)))
        session.flush()
        with pytest.raises(demo.DemoRefused) as refused:
            demo.guard(session, force=False, wiping=True)
        message = str(refused.value)
        assert "echter-kunde.at" in message
        assert "kunde_export.xlsx" in message
        demo.guard(session, force=True, wiping=True)     # the override
        # without wiping, only the catalog reason remains
        with pytest.raises(demo.DemoRefused) as refused:
            demo.guard(session, force=False, wiping=False)
        assert "echter-kunde.at" not in str(refused.value)
    finally:
        session.rollback()
        session.close()


# ---------------------------------------------------------- transport

def test_inline_queue_runs_jobs_in_order_and_keeps_schedules():
    order = []

    def first(x):
        order.append(("first", x))
        queue.enqueue("matching", second, x + 1)

    def second(x):
        order.append(("second", x))

    queue = demo.InlineQueue()
    queue.enqueue("parsing", first, 1)
    queue.enqueue_at("followup", datetime.now(timezone.utc), second, 9,
                     job_id="fixed")
    queue.drain()
    assert order == [("first", 1), ("second", 2)]
    assert [s[2] for s in queue.scheduled] == ["second"]
    assert queue.failures == []


def test_inline_queue_backs_off_on_rate_limits_live_only(monkeypatch):
    from app.llm import LlmCallFailed, RecordingMissing
    monkeypatch.setattr(settings, "llm_provider", "kimi")
    slept, calls = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise LlmCallFailed("HTTPStatusError: 429 Too Many Requests")
        return "ok"

    queue = demo.InlineQueue(sleep=slept.append)
    queue.enqueue("extraction", flaky)
    queue.drain()
    assert slept == [150, 150] and queue.failures == []

    def missing():
        raise RecordingMissing("keine Aufzeichnung")

    queue.enqueue("extraction", missing)
    queue.drain()
    assert len(queue.failures) == 1 and len(slept) == 2   # never retried
    # recorded provider: nothing is retried at all
    monkeypatch.setattr(settings, "llm_provider", "recorded")
    calls.clear()
    queue.enqueue("extraction", flaky)
    queue.drain()
    assert len(calls) == 1 and len(queue.failures) == 2


def test_inline_queue_restores_the_real_transport():
    import app.workers.queue as transport
    before = (transport.enqueue, transport.enqueue_at)
    with demo.inline_queue() as queue:
        assert transport.enqueue == queue.enqueue
    assert (transport.enqueue, transport.enqueue_at) == before


# ------------------------------------------------ one-click start

ROOT = demo.DEMO_DIR.parent
START = ROOT / "scripts" / "windows" / "start_demo.ps1"
STOP = ROOT / "scripts" / "windows" / "stop_demo.ps1"


def test_start_script_is_recorded_sink_guarded_and_launched_by_cmd():
    start = START.read_text(encoding="utf-8-sig")
    # the demo data always comes from the recordings, never live
    assert "LLM_PROVIDER=recorded" in start
    assert "LLM_RECORDINGS_DIR=demo/recordings" in start
    # no pipeline without the mail sink, and never a forced demo
    assert "MAIL_SINK_DIR" in start and "SMTP_HOST" in start
    assert "--force" not in start
    assert "Demo-Daten zurücksetzen? (j/n)" in start or         "Demo-Daten zurücksetzen?" in start
    assert "wsl --shutdown" in start
    for cmd, target in (("Demo starten.cmd", "start_demo.ps1"),
                        ("Demo stoppen.cmd", "stop_demo.ps1"),
                        ("Demo zuruecksetzen.cmd", "start_demo.ps1"),
                        ("Demo starten (EN).cmd", "start_demo.ps1"),
                        ("Demo zuruecksetzen (EN).cmd", "start_demo.ps1")):
        raw = (ROOT / cmd).read_bytes()
        text = raw.decode("ascii")             # cmd.exe: no BOM, no umlauts
        assert target in text and "ExecutionPolicy Bypass" in text
        # cmd.exe misreads LF-only batch files (.gitattributes eol=crlf)
        assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")
    # Windows PowerShell 5.1 reads BOM-less scripts as ANSI
    for script in (START, STOP):
        assert script.read_bytes().startswith(codecs.BOM_UTF8)


def test_english_edition_launchers_and_start_script_switch():
    """'Demo starten (EN).cmd' is the German launcher with -Lang en: the
    demo commands select the English data set with the CLI's own
    --lang, the login link carries ?lang=en (the interface keeps the
    choice in the browser), and the German launchers stay untouched —
    German is the product's default."""
    start = START.read_text(encoding="utf-8-sig")
    assert '[ValidateSet("de", "en")]' in start
    assert '[string]$Lang = "de"' in start
    # the German path never passes --lang: the array is empty unless -Lang
    assert "$DemoLang = @()" in start
    assert 'if ($Lang -ne "de") { $DemoLang = @("--lang", $Lang) }' in start
    demo_call = start[start.index("function Invoke-Demo"):
                      start.index("$loadNow = $false")]
    assert '"scripts.demo") + $DemoLang + $DemoArgs' in demo_call
    assert "scripts.demo @DemoLang status --json" in start
    link = start[start.index('$link = "$link".Trim()'):
                 start.index("Start-Process $link")]
    assert 'lang=$Lang' in link and 'if ($Lang -ne "de")' in link
    for cmd, mode in (("Demo starten (EN).cmd", "-Lang en %*"),
                      ("Demo zuruecksetzen (EN).cmd", "-Lang en reset")):
        text = (ROOT / cmd).read_text(encoding="ascii")
        assert mode in text, cmd
    for cmd in ("Demo starten.cmd", "Demo zuruecksetzen.cmd",
                "Demo stoppen.cmd"):
        assert "-Lang" not in (ROOT / cmd).read_text(encoding="ascii"), cmd


def test_every_recorded_caption_has_an_english_line():
    """demo/record_video.py writes its captions in German; --lang en
    translates line by line and fails the take on a missing line. Catch
    a new German caption without its English twin here, before a
    six-minute recording does."""
    import ast
    import re

    source = (ROOT / "demo" / "record_video.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    tables = {node.targets[0].id: ast.literal_eval(node.value)
              for node in tree.body
              if isinstance(node, ast.Assign)
              and isinstance(node.targets[0], ast.Name)
              and node.targets[0].id in ("CAPTIONS", "CARDS",
                                         "DATA_CAPTIONS", "INTERFACE_NOTE")}
    english = tables["CAPTIONS"]["en"]
    pairs = re.findall(r'take\.caption\(\s*"([^"]*)"\s*,\s*"([^"]*)"\s*\)',
                       source)
    assert len(pairs) >= 20
    scene_lines = {line for pair in pairs for line in pair if line}
    for german in scene_lines:
        assert german in english, german
        assert english[german].strip() and english[german] != german
    assert set(tables["CARDS"]["en"]) == set(tables["CARDS"]["de"]) == \
        {"intro", "outro"}
    # the data-dependent overrides (the English data set's scene 10 is a
    # GERMAN inquiry) name scene lines that exist and carry BOTH caption
    # languages — the German dictionary itself stays as it is
    for data, overrides in tables["DATA_CAPTIONS"].items():
        assert data in ("de", "en")
        for german, per_lang in overrides.items():
            assert german in scene_lines, german
            assert set(per_lang) == {"de", "en"}
            assert all(v.strip() and v != german for v in per_lang.values())
    # every (caption, interface) combination has its honest sentence; the
    # German demo on the German interface says nothing at all
    assert set(tables["INTERFACE_NOTE"]) == {
        ("de", "de"), ("de", "en"), ("en", "de"), ("en", "en")}
    assert tables["INTERFACE_NOTE"][("de", "de")] == ""
    for card in tables["CARDS"].values():
        assert "{interface}" in card["intro"]
        assert "{interface}" not in card["outro"]


def test_start_script_never_truncates_a_native_command_pipeline():
    """`docker ... | Select-Object -First 1` stops the pipeline early, the
    native process is killed and $LASTEXITCODE reads -1: the first real
    start refused a perfectly good login link. Native output is collected
    whole, then filtered."""
    for script in (START, STOP):
        for line in script.read_text(encoding="utf-8-sig").splitlines():
            code = line.split("#", 1)[0]
            if "docker" in code and "Select-Object -First" in code:
                raise AssertionError(f"{script.name}: {line.strip()}")


@pytest.mark.skipif(shutil.which("powershell") is None,
                    reason="Windows PowerShell only")
def test_start_and_stop_scripts_parse():
    for script in (START, STOP):
        check = (f"$t=$null;$e=$null;[System.Management.Automation."
                 f"Language.Parser]::ParseFile('{script}',[ref]$t,"
                 f"[ref]$e)|Out-Null;$e.Count")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", check],
                             capture_output=True, text=True, timeout=60)
        assert out.stdout.strip() == "0", (script.name, out.stdout,
                                           out.stderr)


@pytest.mark.skipif(shutil.which("powershell") is None,
                    reason="Windows PowerShell only")
def test_start_script_reads_env_values_the_way_the_containers_do(tmp_path):
    """MAIL_SINK_DIR="" kept its quotes here (a 2-character value: 'Mail-
    Sink aktiv') while compose and python-dotenv read it as empty and the
    app sent through SMTP. The script's reader now strips one layer of
    matching quotes and inline comments like they do, and its sink rule
    is app.mailsink.active()'s."""
    source = START.read_text(encoding="utf-8-sig")
    functions = source[source.index("function ConvertFrom-EnvValue"):
                       source.index("function Set-EnvValues")]
    env = tmp_path / "probe.env"
    env.write_text("\n".join([
        'MAIL_SINK_DIR=""', "SHADOW_MODE=''", "EMPTY=", "SPACED= # outbox",
        'QUOTED="outbox"', "SINGLE='outbox'", "PLAIN=outbox",
        "COMMENTED=outbox # the demo sink", 'HASHED="a # b"',
        "export EXPORTED=x", "BASE_URL=\"https://kunde.example\"",
        "# MAIL_SINK_DIR=outbox"]) + "\n", encoding="utf-8")
    probe = tmp_path / "probe.ps1"
    probe.write_text(
        functions + f"\n$EnvFile = '{env}'\n"
        "$v = Read-EnvFile\n"
        "foreach ($k in ($v.Keys | Sort-Object)) {"
        " Write-Output \"$k=[$($v[$k])]\" }\n"
        "Write-Output \"sink-empty=$(Test-SinkSetting '' '')\"\n"
        "Write-Output \"sink-dir=$(Test-SinkSetting 'outbox' '')\"\n"
        "Write-Output \"sink-shadow=$(Test-SinkSetting '' 'True')\"\n"
        "Write-Output \"sink-shadow-off=$(Test-SinkSetting '' 'false')\"\n",
        encoding="utf-8-sig")
    out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy",
                          "Bypass", "-File", str(probe)],
                         capture_output=True, text=True, timeout=60)
    lines = set(out.stdout.split())
    for expected in ("MAIL_SINK_DIR=[]", "SHADOW_MODE=[]", "EMPTY=[]",
                     "SPACED=[]", "QUOTED=[outbox]", "SINGLE=[outbox]",
                     "PLAIN=[outbox]", "COMMENTED=[outbox]",
                     "EXPORTED=[x]", "BASE_URL=[https://kunde.example]",
                     "sink-empty=False", "sink-dir=True",
                     "sink-shadow=True", "sink-shadow-off=False"):
        assert expected in lines, (expected, out.stdout, out.stderr)
    assert "HASHED=[a # b]" in out.stdout


def test_start_script_asks_the_containers_on_every_start():
    """The in-container check used to run only when demo data was being
    loaded; a later start ran none. The rendered compose environment is
    judged before anything starts, and the app's own mailsink.active()
    in api AND worker on every start, before the chains are armed."""
    start = START.read_text(encoding="utf-8-sig")
    rendered = start.index("$config.services.$name")
    up = start.index('"compose up"')
    asked = start.index('Step "Mail-Sink in den Containern')
    chains = start.index("Zeitpläne aktivieren")
    load = start.index("if ($loadNow)")
    assert rendered < up < asked < chains < load
    assert "Test-SinkSetting" in start[rendered:up]
    block = start[asked:chains]
    assert '@("api", "worker")' in block
    assert "mailsink.active()" in block
    assert "docker compose stop worker api" in block


# ------------------------------------------------ DEMO evidence mark

@db
def test_demo_evidence_is_marked_and_never_an_unmarked_package_file(
        tmp_path, monkeypatch):
    import app.tenders.package as package_mod
    from app.models import (
        CriterionEvidence,
        EvidenceItem,
        TenderCriterion,
        TenderNotice,
    )
    from app.tenders import procedure as machine
    from app.tenders.evidence_status import (
        DEMO_FILE_PREFIX,
        DEMO_MARK,
        library_overview,
    )
    from app.tenders.missing import missing_proof, report_lines
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path / "pkg")
    session = SessionLocal()
    try:
        notice = TenderNotice(
            source="ted", source_notice_id=f"demotest-{uuid.uuid4().hex}",
            procedure_id=f"demotest-{uuid.uuid4().hex[:8]}",
            notice_type="competition", title="Lieferung Absperrklappen",
            buyer_name="Testwerke", buyer_country="AT", cpv_codes=[],
            relevance_score=1.0, relevance_reasons="test", relevant=True)
        session.add(notice)
        session.flush()
        procedure = machine.procedure_for_notice(session, notice, "worker:t")
        run = uuid.uuid4()
        criteria = [TenderCriterion(
            procedure_id=procedure.id, notice_id=notice.id,
            extraction_run=run, family="eignung-technisch", code=None,
            binds="bidder", verbatim_quote=quote, description=None,
            source_tier="structured", curable=None,
            extraction="deterministic")
            for quote in ("Zertifikat nach DIN EN ISO 9001",
                          "Betriebshaftpflicht 3 Mio. EUR")]
        session.add_all(criteria)
        demo_file = tmp_path / "iso9001.pdf"
        demo_file.write_bytes(b"%PDF-demo")
        real_file = tmp_path / "haftpflicht.pdf"
        real_file.write_bytes(b"%PDF-real")
        demo_item = EvidenceItem(
            kind="zertifikat", title="ISO 9001 — DEMO (fiktiv)",
            attributes={"norm": "ISO 9001", "demo": True,
                        "demo_key": "iso9001"}, file_path=str(demo_file))
        real_item = EvidenceItem(
            kind="versicherung", title="Betriebshaftpflicht",
            attributes={"deckung_eur": 5000000}, file_path=str(real_file))
        session.add_all([demo_item, real_item])
        session.flush()
        match_run = uuid.uuid4()
        for criterion, item in zip(criteria, (demo_item, real_item), strict=True):
            session.add(CriterionEvidence(
                procedure_id=procedure.id, criterion_id=criterion.id,
                evidence_id=item.id, match_run=match_run,
                status="gedeckt", reasons="gültig zur Frist"))
        session.flush()

        report = missing_proof(session, procedure)
        rows = report["sections"]["gedeckt"]
        marked = [r for r in rows if r["demo"]]
        assert len(marked) == 1 and report["demo_evidence"] == 1
        assert marked[0]["reasons"].startswith(DEMO_MARK)
        assert not [r for r in rows if not r["demo"]
                    and DEMO_MARK in r["reasons"]]
        assert any(DEMO_MARK in line for line in report_lines(report))

        manifest = package_mod.assemble_package(session, procedure)
        files = sorted((tmp_path / "pkg" / str(procedure.id)
                        / "10_Nachweise").iterdir())
        demo_copies = [f for f in files if "iso9001" in f.name]
        assert len(demo_copies) == 1
        assert demo_copies[0].name.startswith(DEMO_FILE_PREFIX)
        assert [f for f in files if "haftpflicht" in f.name
                and not f.name.startswith(DEMO_FILE_PREFIX)]
        assert any(g.startswith(DEMO_MARK) for g in manifest["gaps"])
        assert manifest["demo_evidence"] == ["ISO 9001 — DEMO (fiktiv)"]
        assert "ISO 9001 — DEMO (fiktiv)" not in manifest["anlagen"]

        overview = library_overview(session)
        flags = {e["title"]: e["demo"] for e in overview["items"]}
        assert flags["ISO 9001 — DEMO (fiktiv)"] is True
        assert flags["Betriebshaftpflicht"] is False
    finally:
        session.rollback()
        session.close()


@db
def test_demo_tender_never_writes_the_box_profile_and_evidence_idempotent(
        tmp_path, monkeypatch):
    """The demo used to copy its fictional profile to the box's
    config/company_profile.json whenever that was absent (the normal
    state while the company profile is still unset) — every REAL procedure
    was then judged on it. It never writes there now; a copy the old
    demo left (same facts) is ignored by load_profile and removed by
    the demo, a real profile is never touched."""
    import json

    import app.tenders.profile as profile_mod
    from app.models import EvidenceItem
    from scripts import demo_tender
    target = tmp_path / "config" / "company_profile.json"
    monkeypatch.setattr(profile_mod, "PROFILE_PATH", target)
    monkeypatch.setattr(demo_tender, "EVIDENCE_DIR", tmp_path / "evidence")
    assert "unverändert" in demo_tender.ensure_profile()
    assert not target.exists()
    assert profile_mod.load_profile()["company_name"] is None
    assert "(DEMO)" in profile_mod.demo_profile()["company_name"]

    # the old demo's copy (its own comment text differed): no company's data
    target.parent.mkdir(parents=True)
    old_copy = json.loads(profile_mod.DEMO_PROFILE_PATH.read_text(
        encoding="utf-8"))
    old_copy["_comment"] = "kopiert es nach config/company_profile.json"
    target.write_text(json.dumps(old_copy), encoding="utf-8")
    assert profile_mod.load_profile()["company_name"] is None
    assert profile_mod.load_profile()["qes_available"] is None
    assert "entfernt" in demo_tender.ensure_profile()
    assert not target.exists()
    target.write_text('{"company_name": "Echte GmbH"}', encoding="utf-8")
    assert "unverändert" in demo_tender.ensure_profile()
    assert profile_mod.load_profile()["company_name"] == "Echte GmbH"

    session = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        created, present = demo_tender.ensure_evidence(session, now)
        again = demo_tender.ensure_evidence(session, now)
        assert (created, present) == (5, 0) and again == (0, 5)
        rows = session.execute(select(EvidenceItem).where(
            EvidenceItem.attributes["demo"].astext == "true")).scalars().all()
        assert len(rows) == 5
        assert all("DEMO" in r.title for r in rows)
        assert all((tmp_path / "evidence" / f"{r.attributes['demo_key']}"
                    ".pdf").exists() for r in rows)
    finally:
        session.rollback()
        session.close()


@db
def test_demo_facts_reach_only_demo_scoped_procedures(tmp_path,
                                                      monkeypatch):
    """One shared library, one box: the demo's fictional ISO certificate
    and the demo company used to make a REAL procedure read 'gedeckt'
    and 'Russland-Erklärung abgebbar ✓' with no DEMO mark anywhere. Now
    a procedure the demo marked (demo_scope event) is judged on the demo
    company and may use DEMO evidence — its verdict says DEMO; every
    other procedure never sees either, and a run polluted before this
    fix is marked until the next refresh replaces it."""
    import app.tenders.package as package_mod
    import app.tenders.profile as profile_mod
    from app.models import CriterionEvidence, TenderCriterion, TenderNotice
    from app.tenders import procedure as machine
    from app.tenders.evidence import (
        coverage_from_rows,
        match_procedure,
        refresh_coverage,
    )
    from app.tenders.evidence_status import is_demo_evidence
    from app.tenders.gonogo import DEMO_VERDICT_MARK, assess_procedure
    from scripts import demo_tender
    monkeypatch.setattr(profile_mod, "PROFILE_PATH",
                        tmp_path / "company_profile.json")   # absent
    monkeypatch.setattr(demo_tender, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path / "pkg")
    session = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        demo_tender.ensure_evidence(session, now)

        def procedure_with_criteria(title):
            notice = TenderNotice(
                source="ted",
                source_notice_id=f"scope-{uuid.uuid4().hex}",
                procedure_id=f"scope-{uuid.uuid4().hex[:8]}",
                notice_type="competition", title=title,
                buyer_name="Stadtwerke Test", buyer_country="DE",
                cpv_codes=[], relevance_score=1.0,
                relevance_reasons="test", relevant=True)
            session.add(notice)
            session.flush()
            procedure = machine.procedure_for_notice(session, notice,
                                                     "worker:t")
            run = uuid.uuid4()
            for quote in ("Zertifizierung nach DIN EN ISO 9001 oder "
                          "gleichwertig",
                          "Erklärung nach Art. 5k der Verordnung (EU) "
                          "833/2014 (Russland-Sanktionen)"):
                session.add(TenderCriterion(
                    procedure_id=procedure.id, notice_id=notice.id,
                    extraction_run=run, family="eignung-technisch",
                    code=None, binds="bidder", verbatim_quote=quote,
                    description=None, source_tier="structured",
                    curable=None, extraction="deterministic"))
            session.flush()
            return procedure

        real = procedure_with_criteria("Lieferung Absperrklappen (echt)")
        demo = procedure_with_criteria("Lieferung Absperrklappen (Demo)")
        assert demo_tender.mark_demo_scope(session, demo) is True
        assert demo_tender.mark_demo_scope(session, demo) is False

        def backing(procedure):
            rows = session.execute(select(CriterionEvidence).where(
                CriterionEvidence.procedure_id == procedure.id)).scalars()
            from app.models import EvidenceItem
            return [is_demo_evidence(session.get(EvidenceItem, r.evidence_id))
                    for r in rows if r.evidence_id is not None]

        # the demo tender hands in the demo profile; a real procedure
        # never gets it
        demo_profile = profile_mod.demo_profile()
        real_cov = match_procedure(session, real, demo_profile, now)
        demo_cov = match_procedure(session, demo, demo_profile, now)
        assert not any(backing(real)) and real_cov.demo == 0
        assert any(backing(demo)) and demo_cov.demo >= 1 \
            and demo_cov.gedeckt >= 1

        real_verdict = assess_procedure(session, real, demo_profile,
                                        real_cov, now=now)
        demo_verdict = assess_procedure(session, demo,
                                        profile_mod.load_profile(),
                                        demo_cov, now=now)
        assert "DEMO" not in real_verdict.reasons
        assert "abgebbar" not in real_verdict.reasons    # no demo facts
        assert demo_verdict.reasons.startswith(DEMO_VERDICT_MARK)
        assert "abgebbar" in demo_verdict.reasons        # the demo company

        # the real package's bidder block never carries the demo company
        real_manifest = package_mod.assemble_package(session, real)
        assert any(g.startswith("Bieteradresse unvollständig")
                   for g in real_manifest["gaps"])
        demo_manifest = package_mod.assemble_package(session, demo)
        assert not any(g.startswith("Bieteradresse unvollständig")
                       for g in demo_manifest["gaps"])

        # a run polluted before the fix: the verdict says DEMO, and the
        # next refresh replaces it with a demo-free run
        (iso_row,) = [r for r in session.execute(
            select(CriterionEvidence, TenderCriterion).join(
                TenderCriterion,
                CriterionEvidence.criterion_id == TenderCriterion.id)
            .where(CriterionEvidence.procedure_id == demo.id)).all()
            if "9001" in r[1].verbatim_quote]
        polluted = uuid.uuid4()
        for criterion in session.execute(select(TenderCriterion).where(
                TenderCriterion.procedure_id == real.id)).scalars():
            session.add(CriterionEvidence(
                procedure_id=real.id, criterion_id=criterion.id,
                evidence_id=(iso_row[0].evidence_id
                             if "9001" in criterion.verbatim_quote
                             else None),
                match_run=polluted, status="gedeckt", reasons="alt"))
        session.flush()
        stale = coverage_from_rows(session, real)
        assert stale.demo == 1
        assert assess_procedure(session, real, profile_mod.load_profile(),
                                stale, now=now).reasons.startswith(
            DEMO_VERDICT_MARK)
        refreshed = refresh_coverage(session, real,
                                     profile_mod.load_profile(), now)
        assert refreshed.rerun == "abweichung"
        assert refreshed.coverage.demo == 0
        assert coverage_from_rows(session, real).demo == 0
    finally:
        session.rollback()
        session.close()


@db
def test_demo_scoped_package_never_passes_the_ready_gate(tmp_path,
                                                         monkeypatch):
    """A demo-scoped procedure is judged on the fictional company, which
    FILLS the bidder address — so the 'Bieteradresse unvollständig' gaps
    never fired, and a package whose criteria hit only real (non-DEMO)
    evidence had zero gaps: the ready gate passed it with the DEMO firm
    in the X84 bidder block and the declarations."""
    import app.tenders.package as package_mod
    import app.tenders.profile as profile_mod
    from app.models import (
        CriterionEvidence,
        EvidenceItem,
        TenderCriterion,
        TenderNotice,
    )
    from app.tenders import procedure as machine
    from scripts import demo_tender
    monkeypatch.setattr(profile_mod, "PROFILE_PATH",
                        tmp_path / "company_profile.json")   # absent
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path / "pkg")
    session = SessionLocal()
    try:
        notice = TenderNotice(
            source="ted", source_notice_id=f"demogate-{uuid.uuid4().hex}",
            procedure_id=f"demogate-{uuid.uuid4().hex[:8]}",
            notice_type="competition", title="Lieferung Absperrklappen",
            buyer_name="Testwerke", buyer_country="AT", cpv_codes=[],
            relevance_score=1.0, relevance_reasons="test", relevant=True)
        session.add(notice)
        session.flush()
        procedure = machine.procedure_for_notice(session, notice, "worker:t")
        demo_tender.mark_demo_scope(session, procedure)
        criterion = TenderCriterion(
            procedure_id=procedure.id, notice_id=notice.id,
            extraction_run=uuid.uuid4(), family="eignung-wirtschaftlich",
            code=None, binds="bidder",
            verbatim_quote="Betriebshaftpflicht 3 Mio. EUR",
            description=None, source_tier="structured", curable=None,
            extraction="deterministic")
        real_file = tmp_path / "haftpflicht.pdf"
        real_file.write_bytes(b"%PDF-real")
        real_item = EvidenceItem(
            kind="versicherung", title="Betriebshaftpflicht",
            attributes={"deckung_eur": 5000000}, file_path=str(real_file))
        session.add_all([criterion, real_item])
        session.flush()
        session.add(CriterionEvidence(
            procedure_id=procedure.id, criterion_id=criterion.id,
            evidence_id=real_item.id, match_run=uuid.uuid4(),
            status="gedeckt", reasons="gültig zur Frist"))
        session.flush()

        manifest = package_mod.assemble_package(session, procedure)
        assert manifest["gaps"] == [package_mod.DEMO_PROFILE_GAP]
        assert manifest["demo_profile"] is True
        refusal = package_mod.ready_refusal(session, procedure)
        assert refusal["gaps"] == [package_mod.DEMO_PROFILE_GAP]
    finally:
        session.rollback()
        session.close()


@db
def test_prepare_procedure_scopes_before_the_first_verdict(tmp_path,
                                                           monkeypatch):
    """The story procedure is marked before harvest computes its first
    verdict: no unmarked verdict of a demo procedure exists, ever."""
    import app.tenders.assess as assess_mod
    import app.tenders.profile as profile_mod
    from app.models import TenderNotice
    from app.tenders.gonogo import DEMO_VERDICT_MARK
    from app.tenders.procedure import procedure_for_notice
    from scripts import demo_tender
    monkeypatch.setattr(profile_mod, "PROFILE_PATH",
                        tmp_path / "company_profile.json")
    harvest = assess_mod.harvest_notice_criteria
    scoped_at_harvest = []

    def spy(session_, notice_, profile=None):
        scoped_at_harvest.append(profile_mod.is_demo_procedure(
            session_, procedure_for_notice(session_, notice_, "worker:t")))
        return harvest(session_, notice_, profile)
    monkeypatch.setattr(assess_mod, "harvest_notice_criteria", spy)
    session = SessionLocal()
    try:
        notice = TenderNotice(
            source="ted", source_notice_id=f"story-{uuid.uuid4().hex}",
            procedure_id=f"story-{uuid.uuid4().hex[:8]}",
            notice_type="competition", title="Absperrklappen (Demo)",
            buyer_name="Stadtwerke Test", buyer_country="DE", cpv_codes=[],
            relevance_score=1.0, relevance_reasons="test", relevant=True)
        session.add(notice)
        session.flush()
        done = demo_tender.prepare_procedure(session, notice,
                                             profile_mod.demo_profile())
        procedure = done["procedure"]
        assert profile_mod.is_demo_procedure(session, procedure)
        assert procedure.verdict_reasons.startswith(DEMO_VERDICT_MARK)
        assert scoped_at_harvest == [True]     # before the first verdict
        assert not (tmp_path / "company_profile.json").exists()
    finally:
        session.rollback()
        session.close()


@db
def test_story_notice_the_radar_never_polled_is_ingested_from_its_xml(
        tmp_path, monkeypatch):
    """A fresh demo box never polled TED (the radar is dormant until
    TENDER_SOURCES is set, and its window covers only the last days):
    all three story notices were missing, `tender` printed 'übersprungen'
    and exited 0, and the 5:15 scene had no procedure. The committed
    eForms XML now creates the notice through the eForms parser and
    store.ingest."""
    import app.tenders.profile as profile_mod
    from scripts import demo_tender
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path / "raw"))
    monkeypatch.setattr(profile_mod, "PROFILE_PATH",
                        tmp_path / "company_profile.json")
    story_id = f"story-{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{story_id}.xml").write_bytes(
        (demo.TENDER_DIR / "eforms" / "626044-2026.xml").read_bytes())
    monkeypatch.setattr(demo_tender, "_eforms_copy",
                        lambda notice_id: tmp_path / f"{notice_id}.xml")
    entry = {"source": "ted", "source_notice_id": story_id, "rolle": "t"}
    session = SessionLocal()
    try:
        notice, how = demo_tender.ensure_notice(session, entry)
        assert how == "aus demo/tender/eforms angelegt"
        assert (notice.source, notice.source_notice_id) == ("ted", story_id)
        assert notice.buyer_name == "enercity AG"
        assert notice.buyer_country == "DE"          # not at_eforms' 'AT'
        assert notice.notice_type == "competition"
        assert notice.deadline is not None and notice.cpv_codes
        assert notice.source_url.endswith(story_id)
        assert notice.raw_ref is None     # no TED search hit to archive
        again, how = demo_tender.ensure_notice(session, entry)
        assert again.id == notice.id and how == "vorhanden"

        done = demo_tender.prepare_procedure(session, notice,
                                             profile_mod.demo_profile())
        assert done["eforms"] == "aus demo/tender/eforms archiviert"
        assert notice.eforms_ref is not None
        assert profile_mod.is_demo_procedure(session, done["procedure"])
    finally:
        session.rollback()
        session.close()


@db
def test_story_notice_that_cannot_be_created_fails_the_tender_step(
        tmp_path, monkeypatch, capsys):
    """The start script warns only on a non-zero exit: a story notice
    neither in the database nor creatable is a failure, never a quiet
    'übersprungen'."""
    import app.tenders.profile as profile_mod
    from scripts import demo_tender
    monkeypatch.setattr(profile_mod, "PROFILE_PATH",
                        tmp_path / "company_profile.json")
    monkeypatch.setattr(demo_tender, "ensure_evidence",
                        lambda session, now: (0, 0))
    monkeypatch.setattr(demo_tender, "_eforms_copy",
                        lambda notice_id: tmp_path / "missing.xml")
    code = demo_tender.run([{"source": "ted",
                             "source_notice_id": f"story-{uuid.uuid4().hex}",
                             "rolle": "t"}])
    assert code == 1
    assert "FEHLER" in capsys.readouterr().out


# ------------------------------------------------ recorded end to end

def _snapshot():
    from app.models import LlmCall, Quote
    session = SessionLocal()
    try:
        out = {}
        for story in demo.STORY:
            inquiry = demo.inquiry_for_file(
                session, demo.INQUIRY_DIR / story.file)
            if inquiry is None:
                out[story.key] = None
                continue
            quote = session.execute(select(Quote).where(
                Quote.inquiry_id == inquiry.id)
                .order_by(Quote.version.desc())).scalars().first()
            out[story.key] = (inquiry.status,
                              str(quote.total_net) if quote else None,
                              len(inquiry.positions))
        calls = sorted((row.provider or "", row.success, row.task)
                       for row in session.execute(
                           select(LlmCall.provider, LlmCall.success,
                                  LlmCall.task)
                           .where(LlmCall.inquiry_id.is_not(None))).all())
        return out, calls
    finally:
        session.close()


@db
@pytest.mark.skipif(not RECORDINGS.is_dir(), reason="no demo recordings")
def test_recorded_demo_is_deterministic_idempotent_and_never_live(
        tmp_path, monkeypatch):
    from app.models import InboundMessage, Inquiry, KpiBaseline
    from scripts.seed import seed
    for key, value in (("llm_provider", "recorded"),
                       ("llm_recordings_dir", str(RECORDINGS)),
                       ("llm_record_to", ""),
                       ("llm_model", "kimi-k3"),
                       ("llm_endpoint", ""), ("llm_api_key", ""),
                       ("mail_sink_dir", "outbox"),
                       ("raw_store_path", str(tmp_path)),
                       ("reviewer_emails", "demo.pruefer@example.at"),
                       ("internal_domains", settings.internal_domains),
                       ("mail_sink_from", ""),
                       ("smtp_host", "")):
        monkeypatch.setattr(settings, key, value)
    try:
        assert demo.cmd_reset(force=True) == 0
        assert demo.cmd_run(force=True, only=PLAIN) == 0
        first, calls = _snapshot()
        assert calls and {c[0] for c in calls} == {"recorded"}
        assert all(c[1] for c in calls)
        for story in demo.STORY:
            if story.key in PLAIN:
                assert first[story.key][0] == story.rest, story.key

        # a second run changes nothing: no new inquiry, message or call
        session = SessionLocal()
        counts = lambda: (  # noqa: E731
            session.query(Inquiry).count(),
            session.query(InboundMessage).count())
        before = counts()
        session.close()
        assert demo.cmd_run(force=True, only=PLAIN) == 0
        session = SessionLocal()
        assert counts() == before
        session.close()
        assert _snapshot() == (first, calls)

        # reset + run again: the same end state (determinism)
        assert demo.cmd_reset(force=True) == 0
        assert demo.cmd_run(force=True, only=PLAIN) == 0
        assert _snapshot()[0] == first
    finally:
        session = SessionLocal()
        session.query(KpiBaseline).filter(
            KpiBaseline.note == demo.BASELINE_NOTE).delete()
        session.commit()
        session.close()
        seed()                 # the rest of the suite expects seed data


# ------------------------------------------------ English edition (demo/en)
#
# The same twelve stories in business English (2026-09-27): same senders,
# customers, dates, numbers and prices; story 10 is the GERMAN inquiry of
# the English set. `--lang en` (or DEMO_LANG) selects the edition, the
# reset records it in the data (English catalogue names), and run/load/
# reply refuse a mismatch. The recorded end-to-end run of the English
# set skips until demo/recordings holds the English answers.

import email as _email  # noqa: E402
import json as _json  # noqa: E402
from email import policy as _policy  # noqa: E402

from scripts import author_demo_dataset as author  # noqa: E402

EN = demo.dataset("en")
DE = demo.dataset("de")


def _mail_shape(raw: bytes, images: bool) -> tuple:
    """Headers, text body and attachments of a demo mail, platform-
    independent: image attachments only when `images` (the photo depends
    on a Windows font CI does not have), an xlsx as its unzipped members
    (the zip container's deflate stream is the one zlib-dependent part).
    On the authoring machine the files are byte-compared instead."""
    import io
    import zipfile
    msg = _email.message_from_bytes(raw, policy=_policy.default)
    parts = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        name = part.get_filename()
        if part.get_content_maintype() == "image" and not images:
            parts.append((name, "image", None))
            continue
        payload = part.get_payload(decode=True)
        if name and name.endswith(".xlsx"):
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                payload = {m: archive.read(m) for m in archive.namelist()}
        parts.append((name, part.get_content_type(), payload))
    headers = {k: str(v) for k, v in msg.items()}
    return headers, parts


def _segoe_available() -> bool:
    return author._photo_font(70).getname()[0] == "Segoe Print"


def _recordings_cover_english() -> bool:
    """The English answers exist once the extraction request of every
    plain English story (its subject line is part of the exact request
    text) is found in a committed extract recording."""
    haystack = ""
    for path in (RECORDINGS / "extract").rglob("*.json"):
        try:
            haystack += path.read_text(encoding="utf-8")
        except OSError:
            continue
    subjects = []
    for story in demo.STORY:
        if story.key not in PLAIN:
            continue
        mail = _email.message_from_bytes(EN.story_path(story).read_bytes(),
                                         policy=_policy.default)
        subjects.append(str(mail["Subject"]))
    return bool(subjects) and all(
        _json.dumps(s, ensure_ascii=False)[1:-1] in haystack for s in subjects)


def test_both_editions_regenerate_byte_identical():
    """`python -m scripts.author_demo_dataset` reproduces every committed
    file of BOTH editions (the German recordings and screenshots depend
    on the German bytes; the English recordings will depend on these)."""
    authoring_machine = _segoe_available()
    for lang in author.LANGUAGES:
        root = author.root_for(lang)
        generated = author.edition(lang)
        assert len(generated) == 17, lang
        for relative, payload in generated.items():
            committed = (root / relative).read_bytes()
            if authoring_machine:
                assert committed == payload, f"{lang}/{relative}"
            else:
                assert _mail_shape(committed, False) == \
                    _mail_shape(payload, False), f"{lang}/{relative}"


def test_story_tables_agree_with_the_author_script():
    for lang in demo.LANGUAGES:
        assert {s.key: s.filename(lang) for s in demo.STORY} == \
            author.STORY_FILES[lang]
        assert {k: v[lang] for k, v in demo.REPLIES.items()} == \
            author.REPLY_FILES[lang]
    assert {h[1] for h in demo.HISTORY} == set(author.HISTORY_FILES.values())
    assert demo.STORY[9].file_en == "10_nordic_german.eml"
    # every file the tables name exists in both editions
    for ds in (DE, EN):
        for story in demo.STORY:
            assert ds.story_path(story).is_file(), ds.story_path(story)
        for _, name, *_ in demo.HISTORY:
            assert ds.history_path(name).is_file()
        for key in demo.REPLIES:
            assert ds.reply_path(key).is_file()
        assert ds.rules.is_file() and ds.rules_history.is_file()
        assert ds.customers == demo.DEMO_DIR / "kunden.csv"


def test_english_mails_are_fictional_and_ids_differ_from_the_german_set():
    from app.intake import forward_origins, parse_eml
    ids = set()
    for ds in (DE, EN):
        files = ([ds.story_path(s) for s in demo.STORY]
                 + [ds.history_path(h[1]) for h in demo.HISTORY]
                 + [ds.reply_path(k) for k in demo.REPLIES])
        for path in files:
            raw = path.read_bytes()
            mail = parse_eml(raw)
            assert demo.synthetic_address(mail.sender_email), path.name
            for origin in forward_origins(mail.body_text, mail.sender_email):
                assert demo.synthetic_address(origin), path.name
            mid = demo.message_id_of(raw)
            assert mid.startswith("<demo-en-" if ds is EN else "<demo-"), mid
            ids.add(mid)
    assert len(ids) == 2 * 17
    # same senders and dates per story, different Message-IDs
    for story in demo.STORY:
        de = parse_eml(DE.story_path(story).read_bytes())
        en = parse_eml(EN.story_path(story).read_bytes())
        assert de.sender_email == en.sender_email, story.key
        assert demo.message_id_of(DE.story_path(story).read_bytes()) != \
            demo.message_id_of(EN.story_path(story).read_bytes())


def test_english_edition_detects_as_english_and_story_10_as_german():
    """What intake's birth decides (subject + body) — every English mail
    is 'en' with certainty, the mirrored story 10 is 'de'; the forward of
    09 resolves to the original customer in English form too."""
    from app.intake import parse_eml, resolve_forward
    from app.language import detect_language
    for story in demo.STORY:
        mail = parse_eml(EN.story_path(story).read_bytes())
        guess = detect_language("\n\n".join(
            p for p in (mail.subject, mail.body_text) if p))
        expected = "de" if story.key == "10" else "en"
        assert (guess.code, guess.sure) == (expected, True), story.key
        if story.key == "09":
            origin, source, _ = resolve_forward(mail)
            assert origin == "a.leitner@leitner-heizungsbau.example.at"
            assert source == "text"
            assert mail.subject.startswith("FW: ")
    for name in (h[1] for h in demo.HISTORY):
        mail = parse_eml(EN.history_path(name).read_bytes())
        assert detect_language(mail.body_text).code == "en"
    for key in demo.REPLIES:
        mail = parse_eml(EN.reply_path(key).read_bytes())
        assert detect_language(mail.body_text).code == "en"


def test_english_attachments_carry_the_same_facts():
    """The hostile Excel, the BoQ PDF and the order PDF parse to English
    text with the identical numbers, materials and dates."""
    from app.intake import parse_eml
    from app.parsing import parse_attachment
    texts = {}
    for key in ("02", "03"):
        story = next(s for s in demo.STORY if s.key == key)
        mail = parse_eml(EN.story_path(story).read_bytes())
        (name, mime, payload), = mail.attachments
        texts[key] = parse_attachment(name, mime, payload).text
    (name, mime, payload), = parse_eml(
        EN.reply_path("09").read_bytes()).attachments
    texts["r09"] = parse_attachment(name, mime, payload).text
    excel = texts["02"]
    for token in ("Butterfly valve wafer type", "DN 50", "DN 65", "DN 80",
                  "PN16", "see below", "Subtotal butterfly valves: 16 pcs",
                  '3/4"', '1 1/4"', "PN 40", "1.4408", "F/F",
                  "body GGG40, disc stainless steel", "CW 45/2026"):
        assert token in excel, token
    assert "Absperrklappe" not in excel and "Werkstoff" not in excel
    boq = texts["03"]
    for token in ("01.001 4 pcs Butterfly valve, wafer type, DN125, PN16,",
                  "body EN-GJS-400-15", "max. 90 °C",
                  "body and disc stainless steel 1.4408", "hot water 140 °C",
                  "01.003 6 pcs Butterfly valve, wafer type, DN80, PN10,",
                  "max. 70 °C"):
        assert token in boq, token
    order = texts["r09"]
    assert "Purchase order B-2026-118" in order
    assert "8 pcs ball valve DN20 PN40, 1.4408, female thread" in order
    assert "4 pcs butterfly valve DN125 PN16, GGG40, wafer type" in order


def test_english_spec_phrases_normalize_like_their_german_twins():
    """The verbatim phrases the extractor will copy out of the English
    mails resolve to the SAME canonical values the German set yields —
    the storyline's matches, gaps and dates depend on it."""
    from datetime import date

    from app.normalization import (
        normalize_anschluss,
        normalize_date,
        normalize_quantity,
        normalize_werkstoff,
    )
    ref = date(2026, 9, 22)
    pairs = [
        (normalize_anschluss, "wafer type", "Zwischenflansch"),
        (normalize_anschluss, "wafer", "Zwischenflansch"),
        (normalize_anschluss, "female thread", "Innengewinde"),
        (normalize_anschluss, "female", "IG"),
        (normalize_anschluss, "F/F", "IG/IG"),
        (normalize_werkstoff, "stainless steel 1.4408", "Edelstahl 1.4408"),
        (normalize_werkstoff, "stainless steel", "Edelstahl"),
        (normalize_werkstoff, "body GGG40, disc stainless steel",
         "Gehäuse GGG40, Scheibe Edelstahl"),
        (normalize_werkstoff, "body EN-GJS-400-15", "Gehäuse EN-GJS-400-15"),
        (normalize_werkstoff, "body and disc stainless steel 1.4408",
         "Gehäuse und Scheibe Edelstahl 1.4408"),
        (normalize_werkstoff, "Gehäuse Sphäroguss GGG40", "GGG40"),
        (normalize_quantity, "6 pcs", "6 Stk"),
        (normalize_quantity, "8 pieces", "8 Stück"),
        (normalize_quantity, "12 pcs", "12 St"),
    ]
    for fn, english, german in pairs:
        en, de = fn(english), fn(german)
        assert (en.status, en.value, set(en.candidates)) == \
            (de.status, de.value, set(de.candidates)), (english, german)
    for english, german in (("13 November 2026", "13.11.2026"),
                            ("20 November 2026", "20.11.2026"),
                            ("CW 45/2026", "KW 45/2026"),
                            ("at short notice", "kurzfristig")):
        en, de = normalize_date(english, ref), normalize_date(german, ref)
        assert (en.status, en.value) == (de.status, de.value) == \
            ("ok", de.value), (english, german)
    # 'urgent!' on the fitter's note stays no date, exactly like 'dringend!'
    assert normalize_date("urgent!", ref).status == \
        normalize_date("dringend!", ref).status == "unparsed"


def test_english_price_rules_mirror_the_german_values():
    from scripts.import_price_rules import load_rules_file

    def facts(path):
        out = {}
        for rule in load_rules_file(path):
            key = (rule.get("customer"), rule["type"], rule.get("scope"),
                   rule.get("rabattgruppe"))
            out[key] = (rule.get("discount_pct"), rule.get("floor_pct"),
                        rule["name"])
        return out
    for de_file, en_file in ((DE.rules, EN.rules),
                             (DE.rules_history, EN.rules_history)):
        de, en = facts(de_file), facts(en_file)
        assert de.keys() == en.keys()
        for key in de:
            assert de[key][:2] == en[key][:2], key
            assert de[key][2] != en[key][2]           # names translated
            assert not any(w in en[key][2] for w in ("Stammrabatt",
                                                     "Rabattgruppe",
                                                     "Mindestmarge"))
    names = {r["name"] for r in load_rules_file(EN.rules)}
    assert {"Standard discount Steiner", "Discount group AKE Brunner",
            "Margin floor stainless steel butterfly valves"} <= names
    # the Steiner chain: history 8 % -> current 12 % under ONE name
    (history,) = load_rules_file(EN.rules_history)
    assert history["name"] == "Standard discount Steiner"
    assert history["discount_pct"] == 8


def test_dataset_selection_flag_env_default_and_refusal(monkeypatch):
    monkeypatch.delenv("DEMO_LANG", raising=False)
    assert demo.dataset().lang == "de"
    assert demo.dataset().root == demo.DEMO_DIR
    assert demo.dataset("en").root == demo.DEMO_DIR / "en"
    assert demo.dataset("en").inquiry_dir == demo.DEMO_DIR / "en" / "inquiries"
    assert demo.requested_language() is None
    monkeypatch.setenv("DEMO_LANG", "en")
    assert demo.requested_language() == "en"
    assert demo.dataset().lang == "en"
    assert demo.dataset("de").lang == "de"            # the flag wins
    monkeypatch.setenv("DEMO_LANG", "fr")
    with pytest.raises(demo.DemoRefused, match="fr"):
        demo.dataset()
    # the German module constants stay the German edition (tests, docs)
    assert DE.inquiry_dir == demo.INQUIRY_DIR
    assert DE.reply_path("12") == demo.REPLY_DIR / demo.REPLY_12


def test_lang_flag_is_accepted_before_and_after_the_command():
    assert demo.parse_args(["--lang", "en", "reset"]).lang == "en"
    assert demo.parse_args(["reset", "--lang", "en"]).lang == "en"
    assert demo.parse_args(["run", "--only", "01", "--lang", "en"]).lang == "en"
    assert demo.parse_args(["status", "--json"]).lang is None
    assert getattr(demo.parse_args(["outbox"]), "lang", None) is None
    with pytest.raises(SystemExit):
        demo.parse_args(["reset", "--lang", "fr"])


@db
def test_seed_catalogue_switches_language_in_place_and_back():
    from app.models import CatalogProduct
    from scripts.seed import CATALOG_TEXTS, catalog_language, ensure_seed_catalog
    session = SessionLocal()
    try:
        batch, before = ensure_seed_catalog(session, "de")
        session.flush()
        ids = {p.article_no: p.id for p in before}
        facts = {p.article_no: (p.attributes, p.list_price, p.cost_price,
                                p.rabattgruppe, p.product_family, p.unit)
                 for p in before}
        assert catalog_language(session) == "de"

        _, english = ensure_seed_catalog(session, "en")
        session.flush()
        assert catalog_language(session) == "en"
        assert {p.article_no: p.id for p in english} == ids      # in place
        by_no = {p.article_no: p for p in english}
        assert by_no["AK-150-16-GGG40"].name == \
            "Butterfly valve DN150 PN16 ductile iron"
        assert by_no["KH-25-40-14408"].name == \
            "Ball valve DN25 PN40 stainless steel"
        assert by_no["AK-50-16-14408"].description == \
            "Wafer-type butterfly valve DN50 PN16, disc 1.4408, EPDM liner, " \
            "T-max 120 °C"
        for p in english:
            assert (p.attributes, p.list_price, p.cost_price, p.rabattgruppe,
                    p.product_family, p.unit) == facts[p.article_no]
            assert not any(w in p.name for w in ("Absperrklappe",
                                                 "Kugelhahn", "Edelstahl",
                                                 "Sphäroguss"))
        assert len(session.execute(select(CatalogProduct).where(
            CatalogProduct.import_batch_id == batch.id)).scalars().all()) \
            == len(english) == 44

        _, german = ensure_seed_catalog(session, "de")
        session.flush()
        assert catalog_language(session) == "de"
        assert {p.article_no: (p.id, p.name, p.description) for p in german} \
            == {p.article_no: (p.id, p.name, p.description) for p in before}
        assert set(CATALOG_TEXTS) == {"de", "en"}
        with pytest.raises(ValueError):
            ensure_seed_catalog(session, "fr")

        # a hand-edited probe row: no language, never a guess
        by_no["AK-150-16-GGG40"].name = "Klappe (bearbeitet)"
        session.flush()
        assert catalog_language(session) is None
    finally:
        session.rollback()
        session.close()


@db
def test_run_refuses_when_the_loaded_edition_differs():
    from app.models import Customer
    from scripts.seed import ensure_seed_catalog
    session = SessionLocal()
    try:
        session.add(Customer(name="Haustechnik Steiner GmbH (Test)",
                             erp_customer_no="30106"))
        ensure_seed_catalog(session, "en")
        session.flush()
        demo._require_reset(session, EN)                 # matches
        with pytest.raises(demo.DemoRefused) as refused:
            demo._require_reset(session, DE)
        assert "reset --lang de" in str(refused.value)
        assert "Geladene Demo-Sprache: en" in str(refused.value)
        ensure_seed_catalog(session, "de")
        session.flush()
        demo._require_reset(session, DE)
        with pytest.raises(demo.DemoRefused, match="reset --lang en"):
            demo._require_reset(session, EN)
    finally:
        session.rollback()
        session.close()


@db
def test_english_price_rules_load_through_the_real_loader():
    from app.models import PriceRule
    from scripts.import_customers import import_customers, read_rows
    session = SessionLocal()
    try:
        import_customers(session, read_rows(EN.customers.read_bytes()))
        session.flush()
        assert demo.apply_rules(session, EN.rules_history) == 1
        assert demo.apply_rules(session, EN.rules) == 10
        steiner = session.execute(select(PriceRule).where(
            PriceRule.name == "Standard discount Steiner")
            .order_by(PriceRule.version)).scalars().all()
        assert [(r.version, r.params["discount_pct"]) for r in steiner] == \
            [(1, 8), (2, 12)]
        floor = session.execute(select(PriceRule).where(
            PriceRule.name == "Margin floor stainless steel butterfly valves")
        ).scalars().one()
        assert floor.rule_type == "floor_margin"
        assert floor.params["rabattgruppe"] == "AKE"
        assert floor.params["floor_pct"] == 24
    finally:
        session.rollback()
        session.close()


@db
def test_english_reset_and_run_load_the_edition_and_guard_it(
        tmp_path, monkeypatch):
    """reset --lang en: English catalogue, English rules, customers, the
    edition recorded in the data; run --lang en: every English mail rides
    intake (language 'en', story 10 'de', 09 to the original customer)
    and stops at extraction while the recordings lack the English
    answers; run --lang de is refused; status follows the loaded edition."""
    from app.models import Inquiry, KpiBaseline, PriceRule
    from scripts.seed import catalog_language, seed
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    for key, value in (("llm_provider", "recorded"),
                       ("llm_recordings_dir", str(recordings)),
                       ("llm_record_to", ""), ("llm_model", "kimi-k3"),
                       ("llm_endpoint", ""), ("llm_api_key", ""),
                       ("mail_sink_dir", "outbox"),
                       ("raw_store_path", str(tmp_path / "raw")),
                       ("reviewer_emails", "demo.pruefer@example.at"),
                       ("internal_domains", settings.internal_domains),
                       ("mail_sink_from", ""), ("smtp_host", "")):
        monkeypatch.setattr(settings, key, value)
    monkeypatch.delenv("DEMO_LANG", raising=False)
    try:
        # the history quotes need the (missing) English recordings: the
        # base data is loaded and the failures are reported, not hidden
        assert demo.cmd_reset(force=True, lang="en") == 1
        session = SessionLocal()
        try:
            assert catalog_language(session) == "en"
            assert demo.loaded_language(session) == "en"
            names = {r.name for r in session.execute(
                select(PriceRule)).scalars()}
            assert "Standard discount Steiner" in names
            assert not any("Stammrabatt" in n for n in names)
            demo._require_reset(session, EN)
            with pytest.raises(demo.DemoRefused):
                demo._require_reset(session, DE)
        finally:
            session.close()
        with pytest.raises(demo.DemoRefused, match="reset --lang de"):
            demo.cmd_run(force=True, lang="de")
        with pytest.raises(demo.DemoRefused, match="reset --lang de"):
            demo.cmd_load(force=True, lang="de")

        assert demo.cmd_run(force=True, lang="en") == 1     # no recordings
        session = SessionLocal()
        try:
            for story in demo.STORY:
                inquiry = demo.inquiry_for_file(session, EN.story_path(story))
                assert inquiry is not None, story.key
                assert inquiry.status == "extracting", story.key
                assert inquiry.language == ("de" if story.key == "10"
                                            else "en"), story.key
                assert inquiry.customer_id is not None, story.key
                if story.key == "09":
                    assert inquiry.sender_email == \
                        "a.leitner@leitner-heizungsbau.example.at"
                # the German files are NOT in this database
                assert demo.inquiry_for_file(
                    session, DE.story_path(story)) is None
            assert session.query(Inquiry).count() == 15    # 12 + history
        finally:
            session.close()
        status = demo.collect_status()                # follows the data
        assert (status["language"], status["loaded_language"]) == ("en", "en")
        assert status["inquiries"]["10"]["file"] == "10_nordic_german.eml"
        assert all(row["status"] == "extracting"
                   for row in status["inquiries"].values())
        status = demo.collect_status("de")
        assert (status["language"], status["loaded_language"]) == ("de", "en")
        assert all(row["status"] is None
                   for row in status["inquiries"].values())
        # reply needs the English run's #12 — and the matching edition
        with pytest.raises(demo.DemoRefused, match="reset --lang de"):
            demo.cmd_reply(lang="de")
    finally:
        session = SessionLocal()
        session.query(KpiBaseline).filter(
            KpiBaseline.note == demo.BASELINE_NOTE).delete()
        session.commit()
        session.close()
        seed()                 # the rest of the suite expects seed data


@db
@pytest.mark.skipif(not RECORDINGS.is_dir(), reason="no demo recordings")
@pytest.mark.skipif(
    RECORDINGS.is_dir() and not _recordings_cover_english(),
    reason="demo/recordings lacks the English answers — record the English "
           "edition live once (LLM_RECORD_TO, docs/DEMO.md 'Neu aufzeichnen' "
           "with --lang en), then this recorded end-to-end run applies")
def test_recorded_english_demo_is_deterministic_idempotent_and_never_live(
        tmp_path, monkeypatch):
    """The English twin of the German recorded run: the same resting
    states per story, zero live calls, idempotent, deterministic."""
    from app.models import InboundMessage, Inquiry, KpiBaseline
    from scripts.seed import seed
    for key, value in (("llm_provider", "recorded"),
                       ("llm_recordings_dir", str(RECORDINGS)),
                       ("llm_record_to", ""),
                       ("llm_model", "kimi-k3"),
                       ("llm_endpoint", ""), ("llm_api_key", ""),
                       ("mail_sink_dir", "outbox"),
                       ("raw_store_path", str(tmp_path)),
                       ("reviewer_emails", "demo.pruefer@example.at"),
                       ("internal_domains", settings.internal_domains),
                       ("mail_sink_from", ""),
                       ("smtp_host", "")):
        monkeypatch.setattr(settings, key, value)
    monkeypatch.delenv("DEMO_LANG", raising=False)

    def snapshot():
        from app.models import LlmCall, Quote
        session = SessionLocal()
        try:
            out = {}
            for story in demo.STORY:
                inquiry = demo.inquiry_for_file(session, EN.story_path(story))
                if inquiry is None:
                    out[story.key] = None
                    continue
                quote = session.execute(select(Quote).where(
                    Quote.inquiry_id == inquiry.id)
                    .order_by(Quote.version.desc())).scalars().first()
                out[story.key] = (inquiry.status, inquiry.language,
                                  str(quote.total_net) if quote else None,
                                  len(inquiry.positions))
            calls = sorted((row.provider or "", row.success, row.task)
                           for row in session.execute(
                               select(LlmCall.provider, LlmCall.success,
                                      LlmCall.task)
                               .where(LlmCall.inquiry_id.is_not(None))).all())
            return out, calls
        finally:
            session.close()

    try:
        assert demo.cmd_reset(force=True, lang="en") == 0
        assert demo.cmd_run(force=True, only=PLAIN, lang="en") == 0
        first, calls = snapshot()
        assert calls and {c[0] for c in calls} == {"recorded"}
        assert all(c[1] for c in calls)
        for story in demo.STORY:
            if story.key in PLAIN:
                assert first[story.key][0] == story.rest, story.key
                assert first[story.key][1] == ("de" if story.key == "10"
                                               else "en"), story.key

        session = SessionLocal()
        counts = lambda: (  # noqa: E731
            session.query(Inquiry).count(),
            session.query(InboundMessage).count())
        before = counts()
        session.close()
        assert demo.cmd_run(force=True, only=PLAIN, lang="en") == 0
        session = SessionLocal()
        assert counts() == before
        session.close()
        assert snapshot() == (first, calls)

        assert demo.cmd_reset(force=True, lang="en") == 0
        assert demo.cmd_run(force=True, only=PLAIN, lang="en") == 0
        assert snapshot()[0] == first
    finally:
        session = SessionLocal()
        session.query(KpiBaseline).filter(
            KpiBaseline.note == demo.BASELINE_NOTE).delete()
        session.commit()
        session.close()
        seed()                 # the rest of the suite expects seed data


@pytest.mark.parametrize("lang", ["de", "en"])
def test_recorded_reply_scene_replays_in_both_editions(lang, tmp_path,
                                                        monkeypatch):
    """The finale (scene 16): the customer's answer to #12 re-reads the
    WHOLE conversation, so it depends on the exact clarification mail. The
    German draft wording changed with pack v2 and this re-read had no
    recording — the German video take failed on it while the run-only
    tests stayed green. Reset, run #12, reply: recorded answers only."""
    from app.models import KpiBaseline, LlmCall
    from scripts.seed import seed
    for key, value in (("llm_provider", "recorded"),
                       ("llm_recordings_dir", str(RECORDINGS)),
                       ("llm_record_to", ""),
                       ("llm_model", "kimi-k3"),
                       ("llm_endpoint", ""), ("llm_api_key", ""),
                       ("mail_sink_dir", "outbox"),
                       ("raw_store_path", str(tmp_path)),
                       ("reviewer_emails", "demo.pruefer@example.at"),
                       ("internal_domains", settings.internal_domains),
                       ("mail_sink_from", ""),
                       ("smtp_host", "")):
        monkeypatch.setattr(settings, key, value)
    monkeypatch.delenv("DEMO_LANG", raising=False)
    try:
        assert demo.cmd_reset(force=True, lang=lang) == 0
        assert demo.cmd_run(force=True, only=["12"], lang=lang) == 0
        assert demo.cmd_reply(approve_first=True, lang=lang) == 0
        session = SessionLocal()
        try:
            calls = session.execute(
                select(LlmCall.provider, LlmCall.success, LlmCall.task)
                .where(LlmCall.inquiry_id.is_not(None))).all()
            assert calls and {c[0] for c in calls} == {"recorded"}
            assert all(c[1] for c in calls), [c for c in calls if not c[1]]
            story = next(x for x in demo.STORY if x.key == "12")
            book = EN if lang == "en" else DE
            inquiry = demo.inquiry_for_file(session, book.story_path(story))
            assert inquiry is not None and inquiry.status == "in_review"
        finally:
            session.close()
    finally:
        session = SessionLocal()
        session.query(KpiBaseline).filter(
            KpiBaseline.note == demo.BASELINE_NOTE).delete()
        session.commit()
        session.close()
        seed()                 # the rest of the suite expects seed data


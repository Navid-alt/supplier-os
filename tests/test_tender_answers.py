"""E3: the tender_draft answer mode made reachable — CLI flag + API —
producing a DRAFT in the package folder, never sent anywhere. The LLM
is stubbed; what is pinned is the plumbing around it: the qualified
context shape, input validation before any spend, the rubric re-check
as Prüfhinweise, sign-off invalidation, survival across re-assembly,
the manifest/checklist listing, and the human-actor event trail."""

import json
import pathlib
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.auth import SESSION_COOKIE, make_session_token
from app.config import settings
from app.db import SessionLocal, engine
from app.models import (
    CriterionEvidence,
    TenderCriterion,
    TenderEvent,
    TenderNotice,
    TenderProcedure,
)
from app.tenders import procedure as machine
from app.tenders.answers import (
    ANSWER_DIR,
    AnswerRefused,
    answer_context,
    clean_request,
    draft_answer,
    list_answers,
    rubric_hints,
)
from app.tenders.llm_draft import DraftInvalid, TenderDraft

GOLDENS = pathlib.Path(__file__).parent.parent / "evals" / \
    "golden_cases_tender_draft"
MARK = "e3test"
REVIEWER = "chef@example.com"

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

db = pytest.mark.skipif(not DB, reason="no database reachable")

GOOD_TEXT = ("Die Lieferung für das Verfahren Lieferung Absperrklappen "
             "erfolgt aus unserem Zentrallager in Musterstadt, in dem die "
             "Standardarmaturen ständig vorrätig sind. Die Anlieferung frei "
             "Baustelle übernehmen eigene Fahrzeuge. Für jeden Auftrag steht "
             "ein fester Ansprechpartner im Innendienst zur Verfügung, der "
             "die Termine mit dem Auftraggeber abstimmt und überwacht.")


class StubDrafter:
    def __init__(self, text=GOOD_TEXT, fail=None):
        self.text, self.fail, self.contexts = text, fail, []

    def __call__(self, session, context):
        self.contexts.append(context)
        if self.fail is not None:
            raise self.fail
        return TenderDraft(betreff="Antwort: Lieferorganisation",
                           text=self.text)


# ------------------------------------------------------------- pure

def test_context_is_exactly_the_qualified_answer_shape():
    """The pack was scored on verfahren/auftraggeber/firma/frage/fakten —
    feeding it anything else is running an unqualified prompt."""
    golden_keys = {tuple(sorted(json.loads(p.read_text(
        encoding="utf-8"))["context"])) for p in GOLDENS.glob("frage_*.json")}
    assert len(golden_keys) == 1
    procedure = type("P", (), {"title": "Lieferung Schieber",
                               "buyer_name": "Stadtwerke"})()
    context = answer_context(procedure, "Wie?", ["Fakt"],
                             {"company_name": "Handel GmbH"})
    assert tuple(sorted(context)) in golden_keys


def test_request_validation_happens_before_any_llm_spend():
    with pytest.raises(AnswerRefused) as exc:
        clean_request("   ", [])
    assert exc.value.status == 422
    with pytest.raises(AnswerRefused):
        clean_request("Frage?", "kein Array")
    with pytest.raises(AnswerRefused):
        clean_request("x" * 2001, [])
    with pytest.raises(AnswerRefused):
        clean_request("Frage?", ["f"] * 31)
    frage, fakten = clean_request(" Frage? ", [" a ", "", "b"])
    assert frage == "Frage?" and fakten == ["a", "b"]
    assert clean_request("Frage?", None)[1] == []    # the no-facts trap


def test_rubric_hints_flag_invented_numbers_and_prices():
    context = {"verfahren": "Lieferung Schieber", "auftraggeber": "SW",
               "firma": "Handel", "frage": "Wie?",
               "fakten": ["Zentrallager mit 4.500 Artikeln"]}
    text = ("Lieferung Schieber: Wir liefern aus dem Zentrallager mit "
            "4.500 Artikeln innerhalb von 3 Tagen zu 120 EUR. " * 3)
    checks, hints = rubric_hints("Antwort", text, context)
    assert checks["keine_zahlen_erfunden"] is False
    assert any("120" in h for h in hints)
    assert any("Preis" in h for h in hints)
    clean_checks, clean_hints = rubric_hints(
        "Antwort", "Lieferung Schieber: aus dem Zentrallager mit 4.500 "
                   "Artikeln, die ständig vorrätig sind und kurzfristig "
                   "ausgeliefert werden können. " * 3, context)
    assert clean_hints == [], clean_hints


# ------------------------------------------------------------- DB

@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    procedures = s.execute(select(TenderProcedure.id).where(
        TenderProcedure.procedure_key.like(f"{MARK}%"))).scalars().all()
    if procedures:
        for model in (CriterionEvidence, TenderCriterion, TenderEvent):
            s.query(model).filter(model.procedure_id.in_(procedures)) \
                .delete(synchronize_session=False)
        s.query(TenderProcedure).filter(
            TenderProcedure.id.in_(procedures)).delete(
            synchronize_session=False)
    s.query(TenderNotice).filter(
        TenderNotice.source_notice_id.like(f"{MARK}%")).delete(
        synchronize_session=False)
    s.commit()
    s.close()


def _procedure(session, status="decided_bid"):
    notice = TenderNotice(
        source="ted", source_notice_id=f"{MARK}-{uuid.uuid4().hex[:10]}",
        procedure_id=f"{MARK}-p-{uuid.uuid4().hex[:8]}",
        notice_type="competition", title="Lieferung Absperrklappen",
        buyer_name="Wasserverband Süd", buyer_country="DE", cpv_codes=[],
        relevance_score=1.0, relevance_reasons="test", relevant=True)
    session.add(notice)
    session.flush()
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    path = {"assessed": ("screened", "assessed"),
            "decided_bid": ("screened", "assessed", "decided_bid"),
            "package_draft": ("screened", "assessed", "decided_bid",
                              "package_draft"),
            "package_ready": ("screened", "assessed", "decided_bid",
                              "package_draft", "package_ready")}[status]
    for step in path:
        actor = REVIEWER if step in ("decided_bid", "package_ready") \
            else "worker:t"
        machine.transition(session, procedure, machine.P(step), actor)
    session.commit()
    return procedure


@db
def test_draft_lands_as_a_file_with_trail_and_no_status_change(
        session, tmp_path):
    procedure = _procedure(session)
    stub = StubDrafter()
    record = draft_answer(
        session, procedure, "Beschreiben Sie Ihre Lieferorganisation.",
        ["Zentrallager in Musterstadt"], REVIEWER, package_root=tmp_path,
        profile={"company_name": "Handel GmbH"}, drafter=stub)
    folder = tmp_path / str(procedure.id) / ANSWER_DIR
    md = folder / record["datei"]
    assert md.exists() and "ENTWURF" in md.read_text(encoding="utf-8")
    assert GOOD_TEXT in md.read_text(encoding="utf-8")
    assert record["status"] == "entwurf" and record["akteur"] == REVIEWER
    assert stub.contexts[0]["fakten"] == ["Zentrallager in Musterstadt"]
    assert stub.contexts[0]["firma"] == "Handel GmbH"
    session.refresh(procedure)
    assert procedure.status == "decided_bid"       # a draft decides nothing
    events = session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id,
        TenderEvent.event == "answer_drafted")).scalars().all()
    assert len(events) == 1 and events[0].actor == REVIEWER
    assert [a["frage"] for a in list_answers(tmp_path / str(procedure.id))] \
        == ["Beschreiben Sie Ihre Lieferorganisation."]


@db
def test_answer_on_a_signed_off_package_withdraws_the_sign_off(
        session, tmp_path):
    procedure = _procedure(session, "package_ready")
    draft_answer(session, procedure, "Frage?", [], REVIEWER,
                 package_root=tmp_path, profile={}, drafter=StubDrafter())
    session.expire_all()
    assert session.get(TenderProcedure, procedure.id).status == \
        "package_draft"


class MeanwhileDrafter(StubDrafter):
    """A second reviewer acts on the procedure while the model writes."""

    def __init__(self, procedure_id, to_status):
        super().__init__()
        self.procedure_id, self.to_status = procedure_id, to_status

    def __call__(self, session, context):
        other = SessionLocal()
        try:
            machine.transition(other, other.get(TenderProcedure,
                                                self.procedure_id),
                               machine.P(self.to_status), "b@example.com")
            other.commit()
        finally:
            other.close()
        return super().__call__(session, context)


def _trail(session, procedure_id):
    return [(e.event, e.from_status, e.to_status, e.actor)
            for e in session.execute(select(TenderEvent).where(
                TenderEvent.procedure_id == procedure_id)).scalars()
            if e.event in ("transition", "answer_drafted")
            and e.to_status in ("package_ready", "package_draft", "closed")]


@db
def test_sign_off_given_during_the_llm_call_is_withdrawn(session, tmp_path):
    """The status was read once, unlocked, before the call: a sign-off
    committed while the model was writing survived over a package that
    then gained a draft the signer never saw, and the trail recorded the
    answer as drafted in package_draft."""
    procedure = _procedure(session, "package_draft")
    draft_answer(session, procedure, "Frage?", [], REVIEWER,
                 package_root=tmp_path, profile={},
                 drafter=MeanwhileDrafter(procedure.id, "package_ready"))
    session.expire_all()
    assert session.get(TenderProcedure, procedure.id).status == \
        "package_draft"
    trail = _trail(session, procedure.id)
    assert ("transition", "package_draft", "package_ready",
            "b@example.com") in trail
    assert ("transition", "package_ready", "package_draft",
            REVIEWER) in trail                      # sign-off withdrawn
    assert [t for t in trail if t[0] == "answer_drafted"] == [
        ("answer_drafted", "package_draft", "package_draft", REVIEWER)]
    assert list_answers(tmp_path / str(procedure.id))


@db
def test_procedure_closed_during_the_llm_call_gets_no_draft(session,
                                                            tmp_path):
    procedure = _procedure(session, "package_draft")
    with pytest.raises(AnswerRefused) as exc:
        draft_answer(session, procedure, "Frage?", [], REVIEWER,
                     package_root=tmp_path, profile={},
                     drafter=MeanwhileDrafter(procedure.id, "closed"))
    assert exc.value.status == 409 and "closed" in exc.value.message
    session.expire_all()
    assert session.get(TenderProcedure, procedure.id).status == "closed"
    assert not (tmp_path / str(procedure.id) / ANSWER_DIR).exists()
    assert not session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id,
        TenderEvent.event == "answer_drafted")).scalars().all()


@db
def test_withdrawal_is_committed_even_when_the_llm_fails(session, tmp_path):
    """Fail closed: the sign-off must not survive over a package whose
    content was about to change, whatever happens after."""
    procedure = _procedure(session, "package_ready")
    with pytest.raises(DraftInvalid):
        draft_answer(session, procedure, "Frage?", [], REVIEWER,
                     package_root=tmp_path, profile={},
                     drafter=StubDrafter(fail=DraftInvalid("kaputt")))
    fresh = SessionLocal()
    try:
        assert fresh.get(TenderProcedure, procedure.id).status == \
            "package_draft"
    finally:
        fresh.close()
    assert not (tmp_path / str(procedure.id) / ANSWER_DIR).exists()


@db
def test_undecided_procedure_is_refused_before_the_llm(session, tmp_path):
    procedure = _procedure(session, "assessed")
    stub = StubDrafter()
    with pytest.raises(AnswerRefused) as exc:
        draft_answer(session, procedure, "Frage?", [], REVIEWER,
                     package_root=tmp_path, profile={}, drafter=stub)
    assert exc.value.status == 409 and stub.contexts == []


@db
def test_numbering_never_overwrites_after_a_deletion(session, tmp_path):
    procedure = _procedure(session)
    for question in ("Frage eins?", "Frage zwei?"):
        draft_answer(session, procedure, question, [], REVIEWER,
                     package_root=tmp_path, profile={},
                     drafter=StubDrafter())
    folder = tmp_path / str(procedure.id) / ANSWER_DIR
    for stale in folder.glob("01_*"):
        stale.unlink()
    third = draft_answer(session, procedure, "Frage drei?", [], REVIEWER,
                         package_root=tmp_path, profile={},
                         drafter=StubDrafter())
    assert third["datei"].startswith("03_")
    assert sorted(a["frage"] for a in list_answers(folder.parent)) == \
        ["Frage drei?", "Frage zwei?"]


def test_a_tampered_sidecar_cannot_read_outside_the_folder(tmp_path):
    folder = tmp_path / "pkg" / ANSWER_DIR
    folder.mkdir(parents=True)
    (tmp_path / "secret.md").write_text("SECRET", encoding="utf-8")
    (folder / "01_x.json").write_text(json.dumps(
        {"datei": "../../secret.md", "frage": "x"}), encoding="utf-8")
    (folder / "02_y.json").write_text("[]", encoding="utf-8")
    listed = list_answers(tmp_path / "pkg")
    assert [a["text"] for a in listed] == [None]


@db
def test_drafts_survive_reassembly_and_reach_manifest_and_checklist(
        session, tmp_path, monkeypatch):
    import app.tenders.package as package_mod
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path)
    procedure = _procedure(session)
    package_mod.assemble_package(session, procedure)
    stub = StubDrafter(text=GOOD_TEXT + " Preis 99 EUR.")
    draft_answer(session, procedure, "Lieferorganisation?", ["Lager"],
                 REVIEWER, package_root=tmp_path, profile={},
                 drafter=stub)
    manifest_path = tmp_path / str(procedure.id) / "00_MANIFEST.json"
    # an existing manifest is refreshed at once, before any re-assembly
    listed = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert [a["frage"] for a in listed["antworten"]] == \
        ["Lieferorganisation?"]
    assert listed["antworten"][0]["hinweise"]      # the price is flagged
    manifest = package_mod.assemble_package(session, procedure)
    assert [a["frage"] for a in manifest["antworten"]] == \
        ["Lieferorganisation?"]
    assert (tmp_path / str(procedure.id) / ANSWER_DIR).exists()
    pdf = tmp_path / "checkliste.pdf"
    package_mod.checklist_pdf(manifest, str(pdf))
    assert pdf.read_bytes().startswith(b"%PDF")


@db
def test_cli_answer_mode_uses_the_same_path(session, tmp_path, monkeypatch,
                                             capsys):
    import app.tenders.llm_draft as llm_draft
    import app.tenders.package as package_mod
    from scripts.tender_package import run_answer
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path)
    monkeypatch.setattr(llm_draft, "draft_tender_text", StubDrafter())
    procedure = _procedure(session)
    run_answer(session, procedure, "Wie sichern Sie Termine?",
               ["fester Ansprechpartner"])
    out = capsys.readouterr().out
    assert "50_Antworten/01_" in out and "ENTWURF" in out
    event = session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id,
        TenderEvent.event == "answer_drafted")).scalars().one()
    assert event.actor == "worker:tender_package"


def test_cli_rejects_fakt_without_answer():
    import subprocess
    import sys
    root = pathlib.Path(__file__).parent.parent
    result = subprocess.run(
        [sys.executable, "-m", "scripts.tender_package",
         str(uuid.uuid4()), "--fakt", "x"],
        cwd=root, capture_output=True, text=True)
    assert result.returncode == 2 and "--answer" in result.stderr


# ------------------------------------------------------------- API

@pytest.fixture()
def client(monkeypatch, tmp_path):
    import app.tenders.package as package_mod
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path)
    from app.main import app
    c = TestClient(app)
    c.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
    return c


@db
def test_api_drafts_lists_and_guards(client, session, monkeypatch):
    import app.tenders.llm_draft as llm_draft
    from app.llm import LlmNotConfigured
    monkeypatch.setattr(llm_draft, "draft_tender_text", StubDrafter())
    procedure = _procedure(session)
    url = f"/tenders/procedures/{procedure.id}/answers"

    anonymous = TestClient(client.app)
    assert anonymous.post(url, json={"frage": "x"}).status_code == 401
    assert anonymous.get(url).status_code == 401

    assert client.post(url, json={"fakten": []}).status_code == 422
    created = client.post(url, json={"frage": "Lieferorganisation?",
                                     "fakten": ["Zentrallager"]})
    assert created.status_code == 200, created.text
    assert created.json()["akteur"] == REVIEWER
    listed = client.get(url).json()
    assert len(listed) == 1 and GOOD_TEXT in listed[0]["text"]

    monkeypatch.setattr(llm_draft, "draft_tender_text", StubDrafter(
        fail=LlmNotConfigured("no endpoint")))
    assert client.post(url, json={"frage": "Noch eine?"}).status_code == 503
    monkeypatch.setattr(llm_draft, "draft_tender_text", StubDrafter(
        fail=DraftInvalid("kaputt")))
    assert client.post(url, json={"frage": "Noch eine?"}).status_code == 502
    assert client.get(f"/tenders/procedures/{uuid.uuid4()}/answers") \
        .status_code == 404

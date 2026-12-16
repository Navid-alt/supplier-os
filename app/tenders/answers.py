"""Answers to buyer questions (E3): the tender_draft pack's SECOND mode,
eval-qualified (frage_* goldens, 36/36 live) but unreachable until now.

A DRAFT, never an answer: the text lands as a file in the package
folder (50_Antworten/), listed in the manifest, behind the package_ready
human gate — the system sends nothing anywhere (the Begleitschreiben
precedent). The model sees only what the operator hands it: the
question and the facts (`fakten`) — the qualified context shape. Every
draft is re-checked with the SAME rubric that qualified the pack
(invented numbers, prices, meta talk, length); a failed check becomes a
Prüfhinweis on the draft, never a silent pass and never a silent drop.

Adding a draft to a signed-off package (package_ready) invalidates the
sign-off, committed BEFORE the folder is touched — the approved package
is about to change (the tender_package CLI rule). The status is judged
again under the procedure's row lock after the LLM call: a sign-off
given while the model was writing is withdrawn too, and a procedure
that was passed, closed or submitted meanwhile gets no draft."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from app.normalization import fold_text
from app.time_utils import VIENNA

ANSWER_DIR = "50_Antworten"
ANSWERABLE = ("decided_bid", "package_draft", "package_ready")
MAX_QUESTION = 2000
MAX_FACTS = 30
MAX_FACT = 500


class AnswerRefused(Exception):
    """A request the desk must refuse — status maps onto HTTP."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def clean_request(frage, fakten) -> tuple[str, list[str]]:
    """Validate operator input BEFORE any LLM spend. Facts are the only
    material the model may state — empty facts are legal (the
    frage_ohne_fakten trap case: the draft then claims nothing)."""
    if not isinstance(frage, str) or not frage.strip():
        raise AnswerRefused(422, "frage fehlt")
    frage = frage.strip()
    if len(frage) > MAX_QUESTION:
        raise AnswerRefused(422, f"frage länger als {MAX_QUESTION} "
                                 f"Zeichen")
    if fakten is None:
        fakten = []
    if not isinstance(fakten, list) or not all(
            isinstance(f, str) for f in fakten):
        raise AnswerRefused(422, "fakten muss eine Liste von Texten sein")
    fakten = [f.strip() for f in fakten if f.strip()]
    if len(fakten) > MAX_FACTS:
        raise AnswerRefused(422, f"höchstens {MAX_FACTS} fakten")
    if any(len(f) > MAX_FACT for f in fakten):
        raise AnswerRefused(422, f"ein Fakt ist länger als {MAX_FACT} "
                                 f"Zeichen")
    return frage, fakten


def answer_context(procedure, frage: str, fakten: list[str],
                   profile: dict) -> dict:
    """EXACTLY the qualified answer-mode shape (evals/golden_cases_
    tender_draft/frage_*.json): verfahren, auftraggeber, firma, frage,
    fakten. Anything more is context the pack was never scored on."""
    return {"verfahren": procedure.title,
            "auftraggeber": procedure.buyer_name,
            "firma": profile.get("company_name"),
            "frage": frage, "fakten": fakten}


_HINT_TEXTS = {
    "bezug": "nennt weder Verfahren noch Auftraggeber",
    "laenge": "Länge außerhalb 50–200 Wörter",
    "frage_beantwortet": "greift keinen der Fakten auf",
    "keine_preise": "enthält eine Preisangabe — Preise gehören ins "
                    "Preisblatt",
    "kein_meta": "Meta-Formulierung (Modell spricht über sich) — "
                 "entfernen",
}


def rubric_hints(betreff: str, text: str, context: dict) -> tuple[dict,
                                                                  list]:
    """The qualification rubric applied to an operational draft. The
    grader lives with the evals — one rubric, two consumers."""
    from evals.tender_draft_eval import grade_draft_case
    graded = grade_draft_case({"betreff": betreff, "text": text},
                              {"context": context})
    hints = []
    for check, passed in graded["checks"].items():
        if passed:
            continue
        if check == "keine_zahlen_erfunden":
            hints.append("Zahl(en) nicht aus Frage/Fakten belegt: "
                         + ", ".join(graded["invented_numbers"])
                         + " — prüfen oder streichen")
        else:
            hints.append(_HINT_TEXTS.get(check, check))
    return graded["checks"], hints


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", fold_text(text)).strip("-")
    return slug[:40].rstrip("-") or "frage"


def _comment_safe(text: str) -> str:
    # the header is an HTML comment: a '--' inside the question would
    # end it early and leak the rest into the answer body
    return text.replace("--", "—").replace("\n", " ")


def _claim_stem(folder: Path, frage: str, meta: dict) -> str:
    """Next free number, claimed by EXCLUSIVE creation of the sidecar:
    counting files reused a number after a deletion and silently
    overwrote the draft that still held it, and two concurrent requests
    must never share one."""
    taken = [int(m.group(1)) for p in folder.glob("*.json")
             if (m := re.match(r"(\d+)_", p.name))]
    number = max(taken, default=0) + 1
    while True:
        stem = f"{number:02d}_{_slug(frage)}"
        try:
            with open(folder / f"{stem}.json", "x", encoding="utf-8",
                      newline="\n") as handle:
                json.dump({"datei": f"{stem}.md", **meta}, handle,
                          ensure_ascii=False, indent=1)
            return stem
        except FileExistsError:
            number += 1


def list_answers(package_dir: Path) -> list[dict]:
    """The drafts on disk, oldest first, from their JSON sidecars —
    what the manifest and the API show. The .md is the human's working
    copy; its CURRENT text is read, edits included."""
    folder = package_dir / ANSWER_DIR
    if not folder.exists():
        return []
    root = folder.resolve()
    out = []
    for meta_path in sorted(folder.glob("*.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(meta, dict) or not isinstance(
                meta.get("frage"), str):
            continue
        # the sidecar NAMES the file the API then reads: a hand-edited
        # '../../.env' must not turn this listing into a file reader
        md = (folder / str(meta.get("datei") or "")).resolve()
        meta["text"] = (md.read_text(encoding="utf-8")
                        if md.is_relative_to(root) and md.suffix == ".md"
                        and md.is_file() else None)
        out.append(meta)
    return out


def manifest_entries(package_dir: Path) -> list[dict]:
    """Manifest view: no draft text (the manifest is a checklist, the
    text lives in the file)."""
    return [{"datei": f"{ANSWER_DIR}/{a['datei']}", "frage": a["frage"],
             "status": a.get("status", "entwurf"),
             "hinweise": a.get("hinweise", []),
             "erstellt": a.get("erstellt")}
            for a in list_answers(package_dir)]


def _refresh_manifest(package_dir: Path) -> None:
    """Keep an EXISTING manifest's answer list current between
    assemblies; everything else in it is assembly-owned and untouched.
    No manifest yet = nothing to refresh (assembly lists them)."""
    path = package_dir / "00_MANIFEST.json"
    if not path.exists():
        return
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["antworten"] = manifest_entries(package_dir)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                    encoding="utf-8", newline="\n")


WITHDRAWAL = {"reason": "Antwort-Entwurf ergänzt — Freigabe erlischt"}


def _lock_for_answer(session, procedure, actor: str) -> None:
    """Row-lock the procedure for the folder write and return with the
    lock HELD (the caller's commit releases it). A procedure that left
    ANSWERABLE meanwhile refuses; a sign-off given meanwhile is withdrawn
    and that withdrawal committed BEFORE the folder is touched — then the
    lock is taken again, in case another sign-off slipped in between."""
    from app.tenders.procedure import P, transition
    for _ in range(5):
        session.flush()
        session.refresh(procedure, with_for_update=True)
        if procedure.status not in ANSWERABLE:
            status = procedure.status
            session.rollback()
            raise AnswerRefused(
                409, f"Verfahren ist inzwischen '{status}' — der Antwort-"
                     f"Entwurf wurde nicht abgelegt")
        if procedure.status != P.PACKAGE_READY.value:
            return
        transition(session, procedure, P.PACKAGE_DRAFT, actor,
                   dict(WITHDRAWAL))
        session.commit()
    raise AnswerRefused(409, "Paket wird gerade wiederholt freigegeben — "
                             "bitte erneut versuchen")


def draft_answer(session, procedure, frage, fakten, actor: str, *,
                 package_root: Path | None = None, profile: dict | None = None,
                 drafter=None, now: datetime | None = None) -> dict:
    """One answer draft for one buyer question. `drafter` is the LLM
    call (draft_tender_text by default — tests inject a stub). Commits:
    the sign-off invalidation (if any) first, then the llm_call row
    (observability survives a later failure), then the event."""
    from app.tenders.procedure import P, record_event, transition
    from app.tenders.profile import load_profile

    frage, fakten = clean_request(frage, fakten)
    if procedure.status not in ANSWERABLE:
        raise AnswerRefused(
            409, f"Verfahren ist '{procedure.status}' — Antworten werden "
                 f"erst nach der Bieten-Entscheidung entworfen "
                 f"(decided_bid)")
    if package_root is None:
        from app.tenders.package import PACKAGE_ROOT
        package_root = PACKAGE_ROOT
    from app.tenders.profile import profile_for
    profile = profile_for(session, procedure,
                          load_profile() if profile is None else profile)
    if drafter is None:
        from app.tenders.llm_draft import draft_tender_text
        drafter = draft_tender_text
    now = now or datetime.now(timezone.utc)

    if procedure.status == P.PACKAGE_READY.value:
        transition(session, procedure, P.PACKAGE_DRAFT, actor,
                   dict(WITHDRAWAL))
        session.commit()

    context = answer_context(procedure, frage, fakten, profile)
    from app.tenders.llm_draft import DraftInvalid
    try:
        draft = drafter(session, context)
    except DraftInvalid:
        # the call happened and was logged in THIS session: a schema-
        # invalid output must stay visible in llm_call, not roll back
        # with the request
        session.commit()
        raise
    session.commit()                     # llm_call observability

    # the status was read once, unlocked, BEFORE a call that takes tens
    # of seconds: a sign-off (or a pass/close/submit) landing meanwhile
    # went unnoticed — the answer landed in a package still marked
    # ready, and the event misstated the status. Re-judge under the lock
    # and hold it until the folder write is committed.
    _lock_for_answer(session, procedure, actor)

    checks, hints = rubric_hints(draft.betreff, draft.text, context)
    package_dir = package_root / str(procedure.id)
    folder = package_dir / ANSWER_DIR
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"frage": frage, "fakten": fakten,
            "betreff": draft.betreff, "status": "entwurf",
            "erstellt": now.astimezone(VIENNA).isoformat(),
            "akteur": actor, "pruefung": checks, "hinweise": hints}
    stem = _claim_stem(folder, frage, meta)
    header = ["<!-- ENTWURF — Antwort auf eine Frage des Auftraggebers; "
              "prüfen, anpassen, freigeben. Nichts wird automatisch "
              "versendet. -->",
              f"<!-- Frage: {_comment_safe(frage)} -->"]
    if hints:
        header.append(f"<!-- Prüfhinweise: "
                      f"{_comment_safe(' · '.join(hints))} -->")
    (folder / f"{stem}.md").write_text(
        "\n".join(header) + f"\n\n{draft.text}\n", encoding="utf-8",
        newline="\n")
    _refresh_manifest(package_dir)
    record_event(session, procedure, actor, "answer_drafted",
                 {"datei": f"{ANSWER_DIR}/{stem}.md",
                  "frage": frage[:200], "hinweise": len(hints)})
    session.commit()
    return {"datei": f"{stem}.md", **meta,
            "text": (folder / f"{stem}.md").read_text(encoding="utf-8")}

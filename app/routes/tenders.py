"""Tender desk & evidence library routes."""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import case, select
from sqlalchemy.orm import Session

from app import auth
from app.db import get_session
from app.llm import LlmCallFailed, LlmNotConfigured
from app.models import TenderNotice, TenderProcedure
from app.response_schemas import TenderProcedureDetailResponse
from app.schemas import TenderAnswerRequest, TenderDecisionRequest
from app.tenders import package as tender_package
from app.tenders import procedure as machine
from app.tenders.answers import AnswerRefused, draft_answer, list_answers
from app.tenders.assess import authoritative_criteria
from app.tenders.deadlines import notice_anomaly, procedure_view
from app.tenders.evidence_status import library_overview
from app.tenders.frameworks import framework_report
from app.tenders.llm_draft import DraftInvalid
from app.tenders.missing import missing_proof
from app.tenders.reminders import active_reminders

router = APIRouter(tags=["tenders"])


@router.get("/tenders")
def list_tenders(relevant: bool = True, limit: int = 100,
                 session: Session = Depends(get_session),
                 reviewer: str = auth.ReviewerDep):
    """Tender radar (M12/T1): newest notices, relevant-only by default —
    pass relevant=false to audit what the scorer set aside. Read-only."""
    query = select(TenderNotice).order_by(
        TenderNotice.publication_date.desc().nulls_last()
    ).limit(max(1, min(limit, 500)))
    if relevant:
        query = query.where(TenderNotice.relevant.is_(True))
    return [
        {
            "deadline_kind": n.deadline_kind,
            "deadline_anomaly": notice_anomaly(n),
            "publication_note": (
                None if n.publication_date is not None
                else "Quelle nennt kein Veröffentlichungsdatum"
                + (" (Kerndaten-Ex-post-Meldung)"
                   if n.source == "kerndaten" and n.notice_type == "result"
                   else "")
            ),
            "id": str(n.id),
            "source": n.source,
            "source_notice_id": n.source_notice_id,
            "procedure_id": n.procedure_id,
            "notice_type": n.notice_type,
            "title": n.title,
            "buyer_name": n.buyer_name,
            "buyer_country": n.buyer_country,
            "cpv_codes": n.cpv_codes,
            "contract_nature": n.contract_nature,
            "publication_date": (
                n.publication_date.isoformat() if n.publication_date else None
            ),
            "deadline": n.deadline.isoformat() if n.deadline else None,
            "framework": n.framework,
            "legal_basis": n.legal_basis,
            "source_url": n.source_url,
            "relevance_score": n.relevance_score,
            "relevance_reasons": n.relevance_reasons,
            "cross_source_duplicate": n.cross_source_duplicate_of is not None,
        }
        for n in session.execute(query).scalars()
    ]


@router.get("/tenders/frameworks")
def tender_frameworks(session: Session = Depends(get_session),
                      reviewer: str = auth.ReviewerDep):
    """Winner intelligence (M12/T2): awards with known contract ends plus
    the labeled 3-year watch list. Deterministic, computed at call time."""
    return framework_report(session)


@router.get("/tenders/procedures")
def tender_procedures(status: str | None = None, limit: int = 100,
                      session: Session = Depends(get_session),
                      reviewer: str = auth.ReviewerDep):
    """The desk view (M12/T4): procedures with their verdicts, nearest
    deadline first. Verdicts are decision AIDS — deciding is the
    human's edge below."""
    is_archived = TenderProcedure.status.in_(("expired", "closed"))
    query = select(TenderProcedure).order_by(
        case((is_archived, 1), else_=0),
        case((is_archived, None), else_=TenderProcedure.deadline)
        .asc().nulls_last(),
        case((is_archived, TenderProcedure.deadline), else_=None)
        .desc().nulls_last(),
        TenderProcedure.id,
    ).limit(max(1, min(limit, 500)))
    if status:
        query = query.where(TenderProcedure.status == status)
    procedures = session.execute(query).scalars().all()
    reminders = active_reminders(session, procedures)
    return [
        {
            "id": str(p.id),
            "procedure_key": p.procedure_key,
            "title": p.title,
            "buyer_name": p.buyer_name,
            "buyer_country": p.buyer_country,
            "status": p.status,
            "verdict": p.verdict,
            "verdict_reasons": p.verdict_reasons,
            **procedure_view(p),
            "reminders": reminders.get(p.id, []),
        }
        for p in procedures
    ]


@router.get(
    "/tenders/procedures/{procedure_id}",
    response_model=TenderProcedureDetailResponse,
)
def tender_procedure_detail(procedure_id: uuid.UUID,
                            session: Session = Depends(get_session),
                            reviewer: str = auth.ReviewerDep):
    """One procedure with its authoritative criteria and the latest
    Fehlende-Nachweise-Liste (T5). The report is None until an
    evidence run exists — never an invented all-clear."""
    procedure = session.get(TenderProcedure, procedure_id)
    if procedure is None:
        raise HTTPException(404, "unbekanntes Verfahren")
    criteria = authoritative_criteria(session, procedure)
    return {
        "id": str(procedure.id),
        "title": procedure.title,
        "procedure_key": procedure.procedure_key,
        "buyer_name": procedure.buyer_name,
        "buyer_country": procedure.buyer_country,
        "status": procedure.status,
        "verdict": procedure.verdict,
        "verdict_reasons": procedure.verdict_reasons,
        **procedure_view(procedure),
        "reminders": active_reminders(session, [procedure]).get(
            procedure.id, []
        ),
        "criteria": [
            {
                "id": str(c.id),
                "family": c.family,
                "code": c.code,
                "binds": c.binds,
                "source_tier": c.source_tier,
                "extraction": c.extraction,
                "curable": c.curable,
                "confidence": c.confidence,
                "quote": c.verbatim_quote,
                "description": c.description,
            }
            for c in criteria
        ],
        "nachweis_check": missing_proof(session, procedure),
    }


@router.post("/tenders/procedures/{procedure_id}/decide")
def tender_decide(procedure_id: uuid.UUID, decision: TenderDecisionRequest,
                  session: Session = Depends(get_session),
                  reviewer: str = auth.ReviewerDep):
    """The HUMAN edges: {"decision": "bid"|"pass"|"ready"|"submitted"|
    "close", "note": "..."}. 'ready' = manifest sign-off, 'submitted' =
    the platform upload happened (the system NEVER submits)."""
    target = session.get(TenderProcedure, procedure_id)
    if target is None:
        raise HTTPException(404, "unbekanntes Verfahren")
    choice = (decision.decision or "").strip().lower()
    edges = {
        "bid": machine.P.DECIDED_BID,
        "pass": machine.P.DECIDED_PASS,
        "ready": machine.P.PACKAGE_READY,
        "submitted": machine.P.SUBMITTED,
        "close": machine.P.CLOSED,
    }
    if choice not in edges:
        raise HTTPException(
            422, "decision muss bid|pass|ready|submitted|close sein"
        )
    to_status = edges[choice]
    if choice == "ready":
        session.flush()
        session.refresh(target, with_for_update=True)
        refusal = tender_package.ready_refusal(session, target)
        if refusal is not None:
            raise HTTPException(409, refusal)
    try:
        machine.transition(
            session, target, to_status, reviewer, {"note": decision.note}
        )
    except machine.IllegalTransition as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return {"id": str(target.id), "status": target.status}


@router.get("/tenders/procedures/{procedure_id}/answers")
def tender_answers(procedure_id: uuid.UUID,
                   session: Session = Depends(get_session),
                   reviewer: str = auth.ReviewerDep):
    """The answer DRAFTS in the package folder (E3), current file text
    included — the human edits the file, this shows what is there."""
    if session.get(TenderProcedure, procedure_id) is None:
        raise HTTPException(404, "unbekanntes Verfahren")
    return list_answers(tender_package.PACKAGE_ROOT / str(procedure_id))


@router.post("/tenders/procedures/{procedure_id}/answers")
def tender_answer_draft(procedure_id: uuid.UUID,
                        payload: TenderAnswerRequest,
                        session: Session = Depends(get_session),
                        reviewer: str = auth.ReviewerDep):
    """{"frage": "...", "fakten": ["...", ...]} -> one DRAFT answer via
    the qualified tender_draft pack (answer mode), written to the
    package folder and listed in the manifest."""
    procedure = session.get(TenderProcedure, procedure_id)
    if procedure is None:
        raise HTTPException(404, "unbekanntes Verfahren")
    try:
        return draft_answer(
            session, procedure, payload.frage, payload.fakten, reviewer
        )
    except AnswerRefused as exc:
        raise HTTPException(exc.status, exc.message) from exc
    except LlmNotConfigured as exc:
        raise HTTPException(
            503, "LLM nicht konfiguriert — Antwort-Entwurf nicht möglich"
        ) from exc
    except (DraftInvalid, LlmCallFailed) as exc:
        raise HTTPException(
            502, "Entwurf fehlgeschlagen — bitte erneut versuchen"
        ) from exc


@router.get("/evidence")
def evidence_library(include_replaced: bool = True,
                     soon_days: int | None = None,
                     session: Session = Depends(get_session),
                     reviewer: str = auth.ReviewerDep):
    """The Nachweis library with each row's validity status (E2):
    gültig / läuft bald ab / abgelaufen / noch nicht gültig / ersetzt,
    most urgent first. Read-only."""
    if soon_days is not None:
        soon_days = max(0, min(soon_days, 3650))
    return library_overview(
        session, soon_days=soon_days, include_replaced=include_replaced
    )

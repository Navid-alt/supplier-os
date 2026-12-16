"""KPI metrics, diagnostic baseline, snapshots, and monthly PDF report routes."""

import uuid
from datetime import date as date_type
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import auth, rawstore
from app.db import get_session
from app.kpi import (
    baseline_history,
    check_lang,
    compute_kpis,
    month_period,
    previous_month_key,
    set_baseline,
    take_snapshot,
)
from app.kpi_report import report_filename, report_for_month
from app.models import KpiSnapshot
from app.response_schemas import KpiMetricsResponse
from app.schemas import KpiBaselineRequest

router = APIRouter(prefix="/kpis", tags=["kpis"])


def _kpi_lang(lang: str | None) -> str:
    """?lang=en switches labels, definitions and section titles — the
    numbers never change. Unknown values are a client error, never a
    silent fall-back to German."""
    try:
        return check_lang(lang)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/metrics", response_model=KpiMetricsResponse)  # /kpis itself is the SPA page route
def kpis(period: str | None = None, lang: str = "de",
         session: Session = Depends(get_session),
         reviewer: str = auth.ReviewerDep):
    """period = 'YYYY-MM' (calendar month, Europe/Vienna) or 'all';
    lang = 'de' (default) or 'en'."""
    language = _kpi_lang(lang)
    try:
        return compute_kpis(session, period, lang=language)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/snapshot")
def kpi_snapshot(session: Session = Depends(get_session),
                 reviewer: str = auth.ReviewerDep):
    snapshot = take_snapshot(session)
    session.commit()
    return {
        "id": str(snapshot.id),
        "period_end": snapshot.period_end.isoformat(),
    }


@router.get("/report.pdf")
def kpi_report_pdf(month: str | None = None, lang: str = "de",
                   session: Session = Depends(get_session),
                   reviewer: str = auth.ReviewerDep):
    """The monthly one-pager, rendered live (default: previous month);
    lang='en' renders the English edition (same numbers)."""
    language = _kpi_lang(lang)
    try:
        key = month_period(month or previous_month_key()).key
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    pdf = report_for_month(session, key, lang=language)
    return Response(
        pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'inline; filename="{report_filename(key, language)}"'
            )
        },
    )


@router.get("/baseline")
def kpi_baseline(session: Session = Depends(get_session),
                 reviewer: str = auth.ReviewerDep):
    history = baseline_history(session)
    return {"current": history[0] if history else None, "history": history}


@router.post("/baseline")
def set_kpi_baseline(payload: KpiBaselineRequest,
                     session: Session = Depends(get_session),
                     reviewer: str = auth.ReviewerDep):
    """Set the diagnostic baseline for time-to-quote: {"value_hours":
    "36,5", "measured_on": "YYYY-MM-DD", "note": "..."}. INSERT-only —
    the reviewer is the recorded actor, earlier values stay as history."""
    try:
        value = Decimal(str(payload.value_hours).strip().replace(",", "."))
        measured_on = (
            payload.measured_on
            if isinstance(payload.measured_on, date_type)
            else date_type.fromisoformat(str(payload.measured_on))
        )
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(
            422,
            "value_hours muss eine Zahl und measured_on ein Datum "
            "JJJJ-MM-TT sein",
        ) from exc
    if not value.is_finite() or value <= 0:
        raise HTTPException(422, "Ausgangswert muss größer 0 sein")
    if value > Decimal("100000"):
        raise HTTPException(422, "Ausgangswert unplausibel groß")
    try:
        set_baseline(
            session,
            value_hours=value,
            measured_on=measured_on,
            actor=reviewer,
            note=(payload.note or None),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    history = baseline_history(session)
    return {"current": history[0], "history": history}


@router.get("/snapshots")
def kpi_snapshots(kind: str = "monthly", limit: int = 36,
                  session: Session = Depends(get_session),
                  reviewer: str = auth.ReviewerDep):
    rows = session.execute(
        select(KpiSnapshot)
        .where(KpiSnapshot.kind == kind)
        .order_by(KpiSnapshot.period_start.desc())
        .limit(max(1, min(limit, 200)))
    ).scalars()
    return [
        {
            "id": str(s.id),
            "kind": s.kind,
            "period_start": s.period_start.isoformat(),
            "period_end": s.period_end.isoformat(),
            "created_at": s.created_at.isoformat(),
            "report": bool(s.report_ref),
        }
        for s in rows
    ]


@router.get("/snapshots/{snapshot_id}/report.pdf")
def kpi_snapshot_report(snapshot_id: uuid.UUID,
                        session: Session = Depends(get_session),
                        reviewer: str = auth.ReviewerDep):
    """The ARCHIVED one-pager exactly as written on the 1st."""
    snapshot = session.get(KpiSnapshot, snapshot_id)
    if snapshot is None or not snapshot.report_ref:
        raise HTTPException(404, "kein archivierter Bericht")
    path = rawstore.resolve(snapshot.report_ref)
    if path is None or not path.is_file():
        raise HTTPException(404, "Berichtsdatei fehlt im Archiv")
    return Response(
        path.read_bytes(),
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{path.name}"'},
    )

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.services.agent_runtime import suggest_search_field

from .. import audit
from ..analyses import delete_analysis, export_bytes, filter_frame, forecast_series, frames, get_owned, page, risk_distribution
from ..db import get_db
from ..models import Analysis, Company
from ..security import Principal, current_principal

router = APIRouter(prefix="/api/analyses", tags=["analyses"])


def analysis_out(a: Analysis, frame=None) -> dict:
    out = {"id": a.id, "task": a.task, "company_id": a.company_id, "model_version_id": a.model_version_id,
           "input_method": a.input_method, "source_filename": a.source_filename, "records": a.records,
           "summary": a.summary, "advice": a.advice, "alerts": a.alerts, "validation": a.validation,
           "created_at": a.created_at, "created_by": a.created_by}
    if frame is not None:
        columns = [c for c in frame.columns if not str(c).startswith("_")]
        facets = {}
        series_cols = (a.summary or {}).get("series_columns") or (["store_id"] if "store_id" in frame.columns else [])
        for column in ("risk_tier", *series_cols[:1]):
            if column in frame.columns:
                facets[column] = sorted(map(str, frame[column].dropna().unique()))[:500]
        out["series_column"] = series_cols[0] if series_cols else None
        out.update(columns=columns, facets=facets, search_field=suggest_search_field(frame[columns]))
        if a.task == "payment_risk":
            out["distribution"] = risk_distribution(frame)
        else:
            out["series"] = forecast_series(frame, (a.summary or {}).get("target", "units_sold"))
    return out


def _filters(search: str | None = None, field: str | None = None, tier: list[str] | None = Query(None),
             series_col: str | None = None,
             min_score: float | None = Query(None, ge=0, le=1), max_score: float | None = Query(None, ge=0, le=1),
             store: list[str] | None = Query(None), category: list[str] | None = Query(None),
             anomalies_only: bool = False, period: str | None = None, sort: str | None = None,
             desc: bool = True) -> dict:
    return dict(search=search, field=field, tiers=tier, min_score=min_score, max_score=max_score, stores=store,
                categories=category, series_col=series_col, anomalies_only=anomalies_only, period=period, sort=sort, descending=desc)


@router.get("")
def list_analyses(task: str | None = None, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                  principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    query = select(Analysis, Company.name).join(Company, Company.id == Analysis.company_id)
    count = select(func.count()).select_from(Analysis)
    if not principal.is_admin:
        query = query.where(Analysis.company_id == principal.user.company_id)
        count = count.where(Analysis.company_id == principal.user.company_id)
    if task:
        query = query.where(Analysis.task == task)
        count = count.where(Analysis.task == task)
    rows = db.execute(query.order_by(Analysis.created_at.desc()).offset(offset).limit(limit)).all()
    items = []
    for analysis, company in rows:
        item = analysis_out(analysis)
        item.pop("validation", None)
        item["company_name"] = company
        items.append(item)
    return {"items": items, "total": db.scalar(count)}


@router.get("/{analysis_id}")
def get_analysis(analysis_id: str, principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    analysis = get_owned(db, principal, analysis_id)
    return analysis_out(analysis, frames.get(analysis))


@router.get("/{analysis_id}/rows")
def rows(analysis_id: str, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=500),
         filters: dict = Depends(_filters), principal: Principal = Depends(current_principal),
         db: Session = Depends(get_db)):
    analysis = get_owned(db, principal, analysis_id)
    return page(filter_frame(frames.get(analysis), **filters), offset, limit)


@router.get("/{analysis_id}/export")
def export(analysis_id: str, request: Request, format: str = Query("csv", pattern="^(csv|xlsx|json)$"),
           filters: dict = Depends(_filters), principal: Principal = Depends(current_principal),
           db: Session = Depends(get_db)):
    """Download the current filtered rows (csv/xlsx) or the analysis report (json)."""
    analysis = get_owned(db, principal, analysis_id)
    data, media, filename = export_bytes(analysis, filter_frame(frames.get(analysis), **filters), format)
    audit.record(db, "analysis.exported", request=request, target=analysis.id, detail={"format": format})
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.delete("/{analysis_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete(analysis_id: str, request: Request, principal: Principal = Depends(current_principal),
           db: Session = Depends(get_db)):
    analysis = get_owned(db, principal, analysis_id)
    delete_analysis(db, analysis)
    db.commit()
    audit.record(db, "analysis.deleted", request=request, target=analysis_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)

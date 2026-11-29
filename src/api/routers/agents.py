"""The two financial agents, as used by company workspaces."""
from __future__ import annotations

import pandas as pd
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from src.services.agent_runtime import run_forecast, score_payment_risk
from src.services.client_history_input import CURRENT, HISTORY, RECORD_TYPE, editor_columns
from src.services.narrative import narrate

from .. import audit
from ..analyses import save_analysis
from ..db import get_db
from ..registry import active_version, check_task, input_contract, require_active, runtime_meta
from ..schemas import HistoryRowsIn
from ..security import Principal, current_principal, require_company, upload_limiter
from ..settings import get_settings
from ..uploads import parse_table, read_upload_bytes
from .analyses_router import analysis_out

router = APIRouter(prefix="/api/agents", tags=["agents"])


@router.get("/{task}/model")
def model_info(task: str, _: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    """The active model's input contract: which columns a company file must contain."""
    version = active_version(db, check_task(task))
    if version is None:
        return {"available": False, "task": task}
    contract = input_contract(version)
    out = {"available": True, **contract, "activated_at": version.activated_at,
           "validation_metrics": version.validation_metrics, "test_metrics": version.test_metrics}
    if task == "forecast":
        spec = (version.meta or {}).get("forecast_spec") or {}
        out["forecast"] = {k: spec.get(k) for k in ("date_col", "target", "series_cols", "exog", "freq", "horizon", "lags")}
        out["forecast"]["frequency"] = {"D": "daily", "W": "weekly", "M": "monthly"}.get(spec.get("freq"), "")
        out["forecast"]["min_history"] = max(spec.get("lags") or [1])
    if task == "payment_risk":
        out["history_editor_columns"] = editor_columns(contract["prediction_columns"] or contract["features"])
        out["record_types"] = [HISTORY, CURRENT]
        out["thresholds"] = {"high": get_settings().risk_high_threshold, "medium": get_settings().risk_medium_threshold}
    return out


@router.get("/{task}/template")
def template(task: str, _: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    """Empty CSV with the exact headers and order of the active model's training file."""
    version = active_version(db, check_task(task))
    if version is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "No active model for this agent yet.")
    contract = input_contract(version)
    columns = contract["source_columns"] or contract["prediction_columns"]
    if task == "payment_risk" and RECORD_TYPE not in columns:
        columns = [RECORD_TYPE, *columns]
    data = pd.DataFrame(columns=columns).to_csv(index=False).encode("utf-8-sig")
    return Response(data, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{task}_template_{version.id}.csv"'})


def _run_payment_risk(db: Session, principal: Principal, frame: pd.DataFrame, filename: str, method: str):
    settings = get_settings()
    version, model = require_active(db, "payment_risk")
    try:
        result, report, summary, _portfolio, _stats = score_payment_risk(
            frame, model, runtime_meta(version), settings.risk_high_threshold, settings.risk_medium_threshold)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if result is None:
        return None, report
    advice = narrate("payment_risk", summary)
    analysis = save_analysis(db, principal, task="payment_risk", version_id=version.id, result=result,
                             summary=summary, advice=advice, alerts=[], validation=report, filename=filename,
                             method=method)
    db.commit()
    return analysis, report


def _invalid(report: dict):
    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                        {"message": "The file does not match the active model.", "validation": report})


@router.post("/payment_risk/run", status_code=status.HTTP_201_CREATED)
async def payment_risk_upload(request: Request, file: UploadFile = File(...),
                              principal: Principal = Depends(require_company), db: Session = Depends(get_db)):
    upload_limiter.hit(f"agent:{principal.user.id}")
    data = await read_upload_bytes(file)
    frame = parse_table(data, file.filename or "upload.csv")
    analysis, report = await run_in_threadpool(_run_payment_risk, db, principal, frame, file.filename or "", "upload")
    if analysis is None:
        _invalid(report)
    audit.record(db, "analysis.payment_risk", request=request, target=analysis.id, detail={"records": analysis.records})
    return analysis_out(analysis)


@router.post("/payment_risk/history", status_code=status.HTTP_201_CREATED)
async def payment_risk_history(body: HistoryRowsIn, request: Request,
                               principal: Principal = Depends(require_company), db: Session = Depends(get_db)):
    """Score invoices typed in the history table (History rows + Current rows)."""
    frame = pd.DataFrame(body.rows).replace({"": None})
    analysis, report = await run_in_threadpool(_run_payment_risk, db, principal, frame, "history table", "history_table")
    if analysis is None:
        _invalid(report)
    audit.record(db, "analysis.payment_risk", request=request, target=analysis.id, detail={"records": analysis.records})
    return analysis_out(analysis)


def _run_forecast(db: Session, principal: Principal, frame: pd.DataFrame, filename: str, horizon: int):
    version, model = require_active(db, "forecast")
    try:
        result, report, summary, alerts, _drivers = run_forecast(frame, model, runtime_meta(version), horizon)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if result is None:
        return None, report
    advice = narrate("forecast", summary, alerts)
    analysis = save_analysis(db, principal, task="forecast", version_id=version.id, result=result, summary=summary,
                             advice=advice, alerts=alerts, validation=report, filename=filename, method="upload")
    db.commit()
    return analysis, report


@router.post("/forecast/run", status_code=status.HTTP_201_CREATED)
async def forecast_upload(request: Request, file: UploadFile = File(...), horizon: int = Form(30, ge=1, le=365),
                          principal: Principal = Depends(require_company), db: Session = Depends(get_db)):
    upload_limiter.hit(f"agent:{principal.user.id}")
    data = await read_upload_bytes(file)
    frame = parse_table(data, file.filename or "upload.csv")
    analysis, report = await run_in_threadpool(_run_forecast, db, principal, frame, file.filename or "", horizon)
    if analysis is None:
        _invalid(report)
    audit.record(db, "analysis.forecast", request=request, target=analysis.id,
                 detail={"records": analysis.records, "horizon": horizon})
    return analysis_out(analysis)

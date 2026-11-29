"""Company analyses: persistence, server-side filtering, charts and exports."""
from __future__ import annotations

import io
import json
import shutil
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from .models import Analysis
from .security import Principal
from .settings import get_settings
from .storage import ensure_within, read_frame, safe_segment, write_frame
from .training import json_safe, table_rows

INTERNAL_COLUMNS = {"_drivers"}
EXPORT_ROW_LIMIT = 1_000_000


class _FrameCache:
    def __init__(self, size: int = 8):
        self.size = size
        self._items: OrderedDict[str, pd.DataFrame] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, analysis: Analysis) -> pd.DataFrame:
        with self._lock:
            if analysis.id in self._items:
                self._items.move_to_end(analysis.id)
                return self._items[analysis.id]
        frame = read_frame(ensure_within(get_settings().data_root, Path(analysis.result_path)))
        with self._lock:
            self._items[analysis.id] = frame
            while len(self._items) > self.size:
                self._items.popitem(last=False)
        return frame

    def drop(self, analysis_id: str):
        with self._lock:
            self._items.pop(analysis_id, None)


frames = _FrameCache()


def save_analysis(db: Session, principal: Principal, *, task: str, version_id: str, result: pd.DataFrame,
                  summary: dict, advice: dict, alerts: list, validation: dict, filename: str, method: str) -> Analysis:
    analysis = Analysis(company_id=principal.user.company_id, task=task, model_version_id=version_id,
                        input_method=method, source_filename=filename[:255],
                        records=int((~result.get("is_future", pd.Series(False, index=result.index)).fillna(False).astype(bool)).sum()),
                        summary=json_safe(summary), advice=json_safe(advice), alerts=json_safe(alerts),
                        validation=json_safe(validation), result_path="", created_by=principal.user.email)
    db.add(analysis)
    db.flush()
    path = (get_settings().analyses_dir / safe_segment(analysis.company_id) / safe_segment(analysis.id) / "result.pkl.gz")
    write_frame(path, result)
    analysis.result_path = str(path)
    return analysis


def get_owned(db: Session, principal: Principal, analysis_id: str) -> Analysis:
    analysis = db.get(Analysis, analysis_id)
    # Tenant isolation: companies only see their own analyses; admins see all.
    if analysis is None or (not principal.is_admin and analysis.company_id != principal.user.company_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Analysis not found.")
    return analysis


def delete_analysis(db: Session, analysis: Analysis) -> None:
    path = ensure_within(get_settings().data_root, Path(analysis.result_path))
    frames.drop(analysis.id)
    db.delete(analysis)
    db.flush()
    shutil.rmtree(path.parent, ignore_errors=True)


def filter_frame(frame: pd.DataFrame, *, search: str | None = None, field: str | None = None,
                 tiers: list[str] | None = None, min_score: float | None = None, max_score: float | None = None,
                 stores: list[str] | None = None, categories: list[str] | None = None, series_col: str | None = None,
                 anomalies_only: bool = False, period: str | None = None, sort: str | None = None,
                 descending: bool = True) -> pd.DataFrame:
    out = frame
    if tiers and "risk_tier" in out:
        out = out[out["risk_tier"].isin([t.upper() for t in tiers])]
    if "risk_score" in out and (min_score is not None or max_score is not None):
        out = out[out["risk_score"].between(min_score if min_score is not None else 0.0,
                                            max_score if max_score is not None else 1.0)]
    series_col = series_col if series_col in out.columns else ("store_id" if "store_id" in out.columns else None)
    if stores and series_col:
        out = out[out[series_col].astype(str).isin(stores)]
    if categories and "category" in out:
        out = out[out["category"].astype(str).isin(categories)]
    if anomalies_only and "is_anomaly" in out:
        out = out[out["is_anomaly"].fillna(False).astype(bool)]
    if period in {"history", "future"} and "is_future" in out:
        future = out["is_future"].fillna(False).astype(bool)
        out = out[future] if period == "future" else out[~future]
    if search:
        needle = search.strip()
        if field and field in out.columns:
            out = out[out[field].astype(str).str.contains(needle, case=False, na=False, regex=False)]
        else:
            visible = [c for c in out.columns if c not in INTERNAL_COLUMNS]
            mask = pd.Series(False, index=out.index)
            for column in visible:
                mask |= out[column].astype(str).str.contains(needle, case=False, na=False, regex=False)
            out = out[mask]
    if sort and sort in out.columns:
        out = out.sort_values(sort, ascending=not descending, kind="stable", na_position="last")
    return out


def visible(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.drop(columns=[c for c in INTERNAL_COLUMNS if c in frame.columns])


def page(frame: pd.DataFrame, offset: int, limit: int) -> dict[str, Any]:
    chunk = frame.iloc[offset: offset + limit]
    out = visible(chunk)
    for column in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[column]):
            out[column] = out[column].dt.strftime("%Y-%m-%d")
    payload = {"columns": [str(c) for c in out.columns], "rows": table_rows(out), "total": int(len(frame)),
               "offset": offset, "limit": limit}
    if "_drivers" in chunk.columns:
        payload["drivers"] = json_safe(chunk["_drivers"].tolist())
    return payload


def forecast_series(frame: pd.DataFrame, target: str) -> dict[str, Any]:
    """Daily totals for the chart: actuals, fitted values and future projection with its band."""
    if "date" not in frame.columns:
        return {"points": []}
    data = frame.copy()
    data["date"] = pd.to_datetime(data["date"], errors="coerce")
    data = data.dropna(subset=["date"])
    future = data["is_future"].fillna(False).astype(bool) if "is_future" in data else pd.Series(False, index=data.index)
    actual_col = target if target in data.columns else "units_sold"
    hist = data[~future].groupby("date").agg(actual=(actual_col, "sum"), fitted=("forecast_value", "sum")).tail(180)
    points = [{"date": d.strftime("%Y-%m-%d"), "actual": json_safe(r.actual), "fitted": json_safe(r.fitted)}
              for d, r in hist.iterrows()]
    if future.any():
        fut = data[future].copy()
        # Band for the total: combine per-series half-widths as if errors were independent.
        fut["_lo2"] = (fut["forecast_value"] - fut.get("forecast_lower", fut["forecast_value"])) ** 2
        fut["_hi2"] = (fut.get("forecast_upper", fut["forecast_value"]) - fut["forecast_value"]) ** 2
        grouped = fut.groupby("date").agg(forecast=("forecast_value", "sum"), lo2=("_lo2", "sum"), hi2=("_hi2", "sum"))
        for d, r in grouped.iterrows():
            points.append({"date": d.strftime("%Y-%m-%d"), "forecast": json_safe(r.forecast),
                           "lower": json_safe(max(0.0, r.forecast - r.lo2 ** 0.5)), "upper": json_safe(r.forecast + r.hi2 ** 0.5)})
    return {"points": points[-400:]}


def risk_distribution(frame: pd.DataFrame, bins: int = 10) -> list[dict]:
    if "risk_score" not in frame:
        return []
    counts = pd.cut(frame["risk_score"].clip(0, 1), bins=[i / bins for i in range(bins + 1)], include_lowest=True)
    totals = counts.value_counts(sort=False)
    return [{"from": round(i / bins, 2), "to": round((i + 1) / bins, 2), "count": int(v)} for i, v in enumerate(totals)]


def neutralise_formulas(frame: pd.DataFrame) -> pd.DataFrame:
    """Prefix text cells that spreadsheet apps would execute as formulas."""
    out = frame.copy()
    for column in out.columns:
        if out[column].dtype == object:
            text = out[column].astype("string")
            risky = text.str.match(r"^[=+\-@\t\r]", na=False)
            if risky.any():
                out.loc[risky, column] = "'" + text[risky]
    return out


def export_bytes(analysis: Analysis, frame: pd.DataFrame, fmt: str) -> tuple[bytes, str, str]:
    data = neutralise_formulas(visible(frame).head(EXPORT_ROW_LIMIT))
    stem = f"{analysis.id}_{analysis.task}"
    if fmt == "csv":
        return data.to_csv(index=False).encode("utf-8-sig"), "text/csv; charset=utf-8", f"{stem}.csv"
    if fmt == "xlsx":
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            data.to_excel(writer, index=False, sheet_name="Results")
            summary = pd.DataFrame([{"key": k, "value": json.dumps(v, default=str) if isinstance(v, (dict, list)) else v}
                                    for k, v in (analysis.summary or {}).items()])
            summary.to_excel(writer, index=False, sheet_name="Summary")
            advice = analysis.advice or {}
            notes = [{"section": "Headline", "text": advice.get("headline", "")}]
            notes += [{"section": "Observation", "text": t} for t in advice.get("observations", [])]
            notes += [{"section": "Recommendation", "text": t} for t in advice.get("recommendations", [])]
            pd.DataFrame(notes).to_excel(writer, index=False, sheet_name="Recommendations")
            if analysis.alerts:
                pd.DataFrame(analysis.alerts).to_excel(writer, index=False, sheet_name="Alerts")
        return buffer.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"{stem}.xlsx"
    if fmt == "json":
        report = {"analysis_id": analysis.id, "task": analysis.task, "model_version": analysis.model_version_id,
                  "created_at": analysis.created_at.isoformat(), "records": analysis.records,
                  "summary": analysis.summary, "recommendations": analysis.advice, "alerts": analysis.alerts}
        return json.dumps(report, indent=2, default=str).encode(), "application/json", f"{stem}_report.json"
    raise HTTPException(status.HTTP_400_BAD_REQUEST, "Format must be csv, xlsx or json.")

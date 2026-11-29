"""Admin training workflow: upload → schema review → background training → save."""
from __future__ import annotations

import json
import logging
import math
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import select, update

from src.services.flexible_schema import (FlexibleSchema, analyze_dataframe, enhance_schema_with_slm,
                                          enhance_schema_with_slm_forecast, validate_flexible)
from src.services.intelligence import interpret, recommend_model
from src.services.modeling import train_credit, train_forecast

from .db import session_scope
from .models import TrainingJob, TrainingUpload
from .registry import LEGACY_TASK
from .settings import get_settings
from .storage import dump_joblib, ensure_within, load_joblib, read_frame, safe_segment, write_frame

log = logging.getLogger("finance.training")

ALGORITHMS = {
    "payment_risk": ["Logistic Regression", "Random Forest", "Extra Trees", "Hist Gradient Boosting",
                     "Gradient Boosting", "XGBoost"],
    "forecast": ["Ridge", "Random Forest", "Extra Trees", "Hist Gradient Boosting", "Gradient Boosting", "XGBoost"],
}
FORECAST_REQUIRED = ("date", "store_id", "product_id", "units_sold")

_executor = ThreadPoolExecutor(max_workers=int(os.getenv("TRAINING_WORKERS", "1")), thread_name_prefix="training")


def json_safe(value: Any) -> Any:
    """Make metrics and metadata JSON-serialisable (numpy types, NaN, datetimes)."""
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(v) for v in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        f = float(value)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, np.ndarray):
        return json_safe(value.tolist())
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    return value


# ── Uploads and schema ────────────────────────────────────────────────
def suggest_schema(task: str, frame: pd.DataFrame, meanings: dict[str, str] | None = None) -> dict:
    rule_based = analyze_dataframe(frame)
    slm = bool(os.getenv("SLM_ENDPOINT") or os.getenv("AI_ENDPOINT"))
    schema: FlexibleSchema = rule_based
    if slm:
        enhance = enhance_schema_with_slm if task == "payment_risk" else enhance_schema_with_slm_forecast
        try:
            schema = enhance(frame, rule_based, column_meanings=meanings or {})
        except Exception:  # SLM is advisory; fall back to rules
            schema = rule_based
    data = json_safe(asdict(schema))
    columns = [str(c) for c in frame.columns]
    if task == "forecast" and "units_sold" in columns:
        data["suggested_target"] = "units_sold"
    if data.get("suggested_target") not in columns:
        data["suggested_target"] = None
    target = data.get("suggested_target")
    data["suggested_features"] = [c for c in data.get("suggested_features") or [] if c in columns and c != target]
    data["generator"] = "rules + local SLM" if slm and schema is not rule_based else "rule-based analyzer"
    if task == "forecast":
        data["forecast_requirements"] = {"required": list(FORECAST_REQUIRED),
                                         "missing": [c for c in FORECAST_REQUIRED if c not in columns]}
    return data


def quality_report(frame: pd.DataFrame) -> dict:
    missing = frame.isna().sum()
    return {
        "rows": int(len(frame)), "columns": int(frame.shape[1]),
        "duplicates": int(frame.duplicated().sum()), "missing_cells": int(missing.sum()),
        "columns_with_missing": {str(k): int(v) for k, v in missing[missing > 0].items()},
    }


def preview(frame: pd.DataFrame, rows: int = 20) -> dict:
    return {"columns": [str(c) for c in frame.columns], "rows": table_rows(frame.head(rows))}


def table_rows(frame: pd.DataFrame) -> list[list[Any]]:
    out = []
    for record in frame.itertuples(index=False, name=None):
        row = []
        for value in record:
            if isinstance(value, (list, dict)):
                row.append(json_safe(value))
            elif value is None or (not isinstance(value, str) and pd.isna(value)):
                row.append(None)
            elif isinstance(value, (bool, np.bool_)):
                row.append(bool(value))
            elif isinstance(value, (int, float, np.integer, np.floating)):
                row.append(json_safe(value))
            else:
                row.append(str(value))
        out.append(row)
    return out


def store_upload(db, task: str, filename: str, sha: str, frame: pd.DataFrame, actor: str) -> TrainingUpload:
    upload = TrainingUpload(task=task, filename=filename[:255], rows=len(frame), columns=frame.shape[1],
                            sha256=sha, path="", created_by=actor, schema={})
    db.add(upload)
    db.flush()
    path = get_settings().uploads_dir / safe_segment(upload.id) / "data.pkl.gz"
    write_frame(path, frame)
    upload.path = str(path)
    upload.schema = suggest_schema(task, frame)
    return upload


def load_upload_frame(upload: TrainingUpload) -> pd.DataFrame:
    return read_frame(ensure_within(get_settings().data_root, Path(upload.path)))


def delete_upload_files(upload: TrainingUpload) -> None:
    path = ensure_within(get_settings().data_root, Path(upload.path))
    shutil.rmtree(path.parent, ignore_errors=True)


def schema_for_training(base: dict, target: str, features: list[str]) -> FlexibleSchema:
    from src.services.flexible_schema import ColumnInfo

    columns = []
    for item in base.get("columns") or []:
        info = ColumnInfo(**{k: item[k] for k in ColumnInfo.__dataclass_fields__ if k in item})
        info.suggested_role = "target" if info.name == target else "feature" if info.name in features else "ignore"
        columns.append(info)
    return FlexibleSchema(columns=columns, suggested_target=target, suggested_features=features,
                          suggested_ids=base.get("suggested_ids") or [], task_type=base.get("task_type") or "")


# ── Jobs ──────────────────────────────────────────────────────────────
class _Progress:
    """Throttled progress writes so training threads do not hammer the database."""

    def __init__(self, job_id: str):
        self.job_id = job_id
        self.last = 0.0

    def __call__(self, fraction: float, message: str, force: bool = False):
        now = time.monotonic()
        if not force and now - self.last < 0.5:
            return
        self.last = now
        with session_scope() as db:
            db.execute(update(TrainingJob).where(TrainingJob.id == self.job_id)
                       .values(progress=round(max(0.0, min(1.0, fraction)), 3), message=message))


def submit_job(job_id: str) -> None:
    _executor.submit(_run_job_safely, job_id)


def _run_job_safely(job_id: str) -> None:
    try:
        _run_job(job_id)
    except Exception as exc:  # noqa: BLE001 - surface any training failure to the admin
        log.exception("Training job %s failed", job_id)
        with session_scope() as db:
            job = db.get(TrainingJob, job_id)
            if job:
                job.status = "failed"
                job.message = str(exc)[:2000]
                job.finished_at = datetime.now(timezone.utc)


def _run_job(job_id: str) -> None:
    with session_scope() as db:
        job = db.get(TrainingJob, job_id)
        upload = db.get(TrainingUpload, job.upload_id)
        job.status, job.message, job.progress = "running", "Loading training data", 0.02
        params, task, base_schema = dict(job.params), job.task, dict(upload.schema or {})
        frame = load_upload_frame(upload)
    progress = _Progress(job_id)
    target, features = params["target"], params["features"]
    algorithms, meanings = params["algorithms"], params.get("column_meanings") or {}

    progress(0.05, "Validating dataset", force=True)
    schema = schema_for_training(base_schema, target, features)
    data, validation = validate_flexible(frame, schema, training=True)
    validation = json_safe({k: v for k, v in validation.items() if k != "schema"})
    if not validation.get("valid"):
        raise ValueError("; ".join(i["message"] for i in validation.get("issues", []) if i.get("level") == "error")
                         or "Dataset failed validation.")

    runs: list[dict] = []
    if task == "payment_risk":
        def callback(index, total, name):
            progress(0.1 + 0.8 * index / max(total, 1), f"Training {name} ({index + 1}/{total})" if index < total else name)
        runs, best = train_credit(data, algorithms, feature_columns=features, target_column=target,
                                  column_meanings=meanings, progress_callback=callback)
    else:
        missing = [c for c in FORECAST_REQUIRED if c not in data.columns]
        if missing:
            raise ValueError("Forecast training needs these columns: " + ", ".join(missing))
        for index, name in enumerate(algorithms):
            progress(0.1 + 0.8 * index / len(algorithms), f"Training {name} ({index + 1}/{len(algorithms)})", force=True)
            single, _ = train_forecast(data, [name], feature_columns=None, target_column=target, column_meanings=meanings)
            runs.extend(single)

    progress(0.92, "Comparing models", force=True)
    recommendation = recommend_model(LEGACY_TASK[task], runs, validation)
    job_dir = get_settings().jobs_dir / safe_segment(job_id)
    stored_runs = []
    for index, run in enumerate(runs):
        path = job_dir / f"run_{index}.joblib"
        digest = dump_joblib(run["model"], path)
        stored_runs.append(json_safe({
            "index": index, "algorithm": run["algorithm"], "validation": run["validation"], "test": run["test"],
            "model_path": str(path), "sha256": digest,
            **{k: run.get(k) for k in ("features", "raw_features", "prediction_input_columns", "training_source_columns",
                                       "input_contract", "numeric_features", "categorical_features", "target",
                                       "target_source", "removed_features", "column_meanings", "split")},
        }))
    recommended = recommendation.get("recommended_algorithm")
    result = {
        "runs": stored_runs,
        "recommended_index": next((r["index"] for r in stored_runs if r["algorithm"] == recommended), 0),
        "recommendation": json_safe({k: v for k, v in recommendation.items() if k != "evidence"}),
        "quality": validation,
    }
    with session_scope() as db:
        job = db.get(TrainingJob, job_id)
        job.result = result
        job.status, job.progress, job.message = "succeeded", 1.0, "Training complete"
        job.finished_at = datetime.now(timezone.utc)


def run_metadata(job: TrainingJob, run: dict, actor: str) -> tuple[Any, dict]:
    """Load a trained run and build the metadata saved with its model version."""
    model = load_joblib(ensure_within(get_settings().data_root, Path(run["model_path"])), run["sha256"])
    quality = job.result.get("quality") or {}
    comparison = [{"algorithm": r["algorithm"], **(r.get("validation") or {})} for r in job.result["runs"]]
    suggested = job.result["runs"][job.result.get("recommended_index", 0)]["algorithm"]
    assessment = interpret(LEGACY_TASK[job.task], run["test"],
                           {**quality, "model_comparison": comparison, "selection": run["algorithm"], "suggested": suggested})
    meta = {k: run.get(k) for k in ("features", "raw_features", "prediction_input_columns", "training_source_columns",
                                    "input_contract", "numeric_features", "categorical_features", "target",
                                    "target_source", "removed_features", "column_meanings", "split")}
    meta.update({"quality_report": quality, "assessment": json_safe(assessment), "model_comparison": comparison,
                 "suggested_algorithm": suggested, "training_job": job.id, "trained_by": actor,
                 "trained_at": (job.finished_at or datetime.now(timezone.utc)).isoformat()})
    return model, json_safe(meta)


def recover_interrupted_jobs() -> None:
    with session_scope() as db:
        for job in db.scalars(select(TrainingJob).where(TrainingJob.status.in_(("queued", "running")))):
            job.status = "failed"
            job.message = "Interrupted by a server restart. Start the training again."
            job.finished_at = datetime.now(timezone.utc)


def dumps(value: Any) -> str:
    return json.dumps(json_safe(value))

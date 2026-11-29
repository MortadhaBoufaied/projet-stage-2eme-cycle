"""Model registry: one active version per task, files on disk, metadata in the DB."""
from __future__ import annotations

import shutil
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ModelVersion
from .settings import get_settings
from .storage import dump_joblib, ensure_within, load_joblib, safe_segment

TASKS = ("payment_risk", "forecast")
LEGACY_TASK = {"payment_risk": "credit", "forecast": "forecast"}


def check_task(task: str) -> str:
    if task not in TASKS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown task '{task}'. Use one of: {', '.join(TASKS)}.")
    return task


class _ModelCache:
    """Keep a few deserialised models in memory; keyed by version id + hash."""

    def __init__(self, size: int = 6):
        self.size = size
        self._items: OrderedDict[str, Any] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, version: ModelVersion):
        key = f"{version.id}:{version.sha256}"
        with self._lock:
            if key in self._items:
                self._items.move_to_end(key)
                return self._items[key]
        path = ensure_within(get_settings().data_root, Path(version.model_path))
        model = load_joblib(path, version.sha256)
        with self._lock:
            self._items[key] = model
            while len(self._items) > self.size:
                self._items.popitem(last=False)
        return model

    def clear(self):
        with self._lock:
            self._items.clear()


model_cache = _ModelCache()


def new_version_id(task: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{'pr' if task == 'payment_risk' else 'fc'}_{stamp}"


def save_version(db: Session, *, task: str, model: Any, algorithm: str, validation: dict, test: dict,
                 meta: dict, actor: str, job_id: str | None = None, activate: bool = False) -> ModelVersion:
    version_id = new_version_id(task)
    path = get_settings().models_dir / task / safe_segment(version_id) / "model.joblib"
    digest = dump_joblib(model, path)
    version = ModelVersion(id=version_id, task=task, algorithm=algorithm, status="candidate",
                           validation_metrics=validation, test_metrics=test, meta=meta,
                           model_path=str(path), sha256=digest, job_id=job_id, created_by=actor)
    db.add(version)
    db.flush()
    if activate:
        activate_version(db, version, actor)
    return version


def active_version(db: Session, task: str) -> ModelVersion | None:
    return db.scalar(select(ModelVersion).where(ModelVersion.task == task, ModelVersion.status == "active"))


def require_active(db: Session, task: str) -> tuple[ModelVersion, Any]:
    version = active_version(db, task)
    if version is None:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "No active model for this agent yet. Ask the platform administrator to train and activate one.")
    return version, model_cache.get(version)


def activate_version(db: Session, version: ModelVersion, actor: str) -> ModelVersion:
    now = datetime.now(timezone.utc)
    current = active_version(db, version.task)
    if current is not None and current.id != version.id:
        current.status = "archived"
    version.status = "active"
    version.activated_at = now
    version.activated_by = actor
    db.flush()
    return version


def delete_version(db: Session, version: ModelVersion) -> None:
    if version.status == "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "Activate another version before deleting the active one.")
    path = ensure_within(get_settings().data_root, Path(version.model_path))
    db.delete(version)
    db.flush()
    shutil.rmtree(path.parent, ignore_errors=True)


def runtime_meta(version: ModelVersion) -> dict:
    """Metadata in the shape the inference helpers expect."""
    return {**(version.meta or {}), "version_id": version.id, "algorithm": version.algorithm,
            "validation_metrics": version.validation_metrics, "test_metrics": version.test_metrics}


def input_contract(version: ModelVersion) -> dict:
    meta = version.meta or {}
    source = list(meta.get("training_source_columns") or [])
    prediction = list(meta.get("prediction_input_columns") or meta.get("raw_features") or [])
    by_name = {str(i.get("name")): i for i in meta.get("input_contract") or []}
    meanings = {str(k): str(v) for k, v in (meta.get("column_meanings") or {}).items()}
    columns = []
    for position, name in enumerate(source or prediction):
        item = by_name.get(str(name), {})
        columns.append({
            "name": name, "order": position + 1, "dtype": item.get("dtype", "unknown"),
            "required": name in prediction, "role": item.get("role") or ("prediction input" if name in prediction else "training only"),
            "meaning": item.get("meaning") or meanings.get(str(name), ""), "example": item.get("example", ""),
        })
    return {"version_id": version.id, "task": version.task, "algorithm": version.algorithm,
            "source_columns": source, "prediction_columns": prediction, "features": meta.get("features", []),
            "target": meta.get("target"), "columns": columns}

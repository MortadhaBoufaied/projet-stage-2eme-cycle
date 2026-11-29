from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..db import get_db
from ..models import ModelVersion
from ..registry import activate_version, check_task, delete_version, input_contract
from ..security import Principal, require_admin

router = APIRouter(prefix="/api/models", tags=["model registry"], dependencies=[Depends(require_admin)])


def version_out(v: ModelVersion, full: bool = False) -> dict:
    meta = v.meta or {}
    out = {"id": v.id, "task": v.task, "algorithm": v.algorithm, "status": v.status,
           "validation_metrics": v.validation_metrics, "test_metrics": v.test_metrics,
           "created_at": v.created_at, "created_by": v.created_by, "activated_at": v.activated_at,
           "activated_by": v.activated_by, "sha256": v.sha256, "job_id": v.job_id,
           "target": meta.get("target"), "feature_count": len(meta.get("features") or []),
           "split": meta.get("split"), "assessment": meta.get("assessment")}
    if full:
        out["contract"] = input_contract(v)
        out["removed_features"] = meta.get("removed_features")
        out["model_comparison"] = meta.get("model_comparison")
        out["quality_report"] = meta.get("quality_report")
        out["suggested_algorithm"] = meta.get("suggested_algorithm")
    return out


@router.get("")
def list_versions(task: str | None = None, db: Session = Depends(get_db)):
    query = select(ModelVersion).order_by(ModelVersion.created_at.desc())
    if task:
        query = query.where(ModelVersion.task == check_task(task))
    return [version_out(v) for v in db.scalars(query)]


@router.get("/{version_id}")
def get_version(version_id: str, db: Session = Depends(get_db)):
    return version_out(_get(db, version_id), full=True)


@router.post("/{version_id}/activate")
def activate(version_id: str, request: Request, principal: Principal = Depends(require_admin),
             db: Session = Depends(get_db)):
    version = activate_version(db, _get(db, version_id), principal.user.email)
    db.commit()
    audit.record(db, "model.activated", request=request, target=version.id, detail={"task": version.task})
    return version_out(version)


@router.post("/{version_id}/archive")
def archive(version_id: str, request: Request, db: Session = Depends(get_db)):
    version = _get(db, version_id)
    if version.status == "active":
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "This is the active model. Activate another version first; the current one is archived automatically.")
    version.status = "archived"
    db.commit()
    audit.record(db, "model.archived", request=request, target=version.id)
    return version_out(version)


@router.delete("/{version_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete(version_id: str, request: Request, db: Session = Depends(get_db)):
    version = _get(db, version_id)
    delete_version(db, version)
    db.commit()
    audit.record(db, "model.deleted", request=request, target=version_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _get(db: Session, version_id: str) -> ModelVersion:
    version = db.get(ModelVersion, version_id)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Model version not found.")
    return version

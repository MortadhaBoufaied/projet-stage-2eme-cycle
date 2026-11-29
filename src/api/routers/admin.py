from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit
from ..db import get_db
from ..models import Analysis, AuditLog, Company, ModelVersion, TrainingJob, User
from ..registry import TASKS, active_version
from ..schemas import CompanyStatusIn
from ..security import require_admin
from .models import version_out

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.get("/overview")
def overview(db: Session = Depends(get_db)):
    since = datetime.now(timezone.utc) - timedelta(days=30)
    per_task = dict(db.execute(select(Analysis.task, func.count()).group_by(Analysis.task)).all())
    recent = dict(db.execute(select(Analysis.task, func.count()).where(Analysis.created_at >= since)
                             .group_by(Analysis.task)).all())
    active = {}
    for task in TASKS:
        version = active_version(db, task)
        active[task] = version_out(version) if version else None
    jobs = db.scalars(select(TrainingJob).order_by(TrainingJob.created_at.desc()).limit(5)).all()
    return {
        "companies": db.scalar(select(func.count()).select_from(Company)),
        "active_companies": db.scalar(select(func.count()).select_from(Company).where(Company.status == "active")),
        "users": db.scalar(select(func.count()).select_from(User)),
        "model_versions": db.scalar(select(func.count()).select_from(ModelVersion)),
        "analyses": per_task, "analyses_30d": recent, "active_models": active,
        "recent_jobs": [{"id": j.id, "task": j.task, "status": j.status, "progress": j.progress,
                         "message": j.message, "created_at": j.created_at} for j in jobs],
    }


@router.get("/companies")
def companies(db: Session = Depends(get_db)):
    counts = dict(db.execute(select(Analysis.company_id, func.count()).group_by(Analysis.company_id)).all())
    users = dict(db.execute(select(User.company_id, func.count()).group_by(User.company_id)).all())
    last = dict(db.execute(select(Analysis.company_id, func.max(Analysis.created_at)).group_by(Analysis.company_id)).all())
    return [{"id": c.id, "name": c.name, "status": c.status, "created_at": c.created_at,
             "users": users.get(c.id, 0), "analyses": counts.get(c.id, 0), "last_analysis_at": last.get(c.id)}
            for c in db.scalars(select(Company).order_by(Company.created_at.desc()))]


@router.patch("/companies/{company_id}")
def set_company_status(company_id: str, body: CompanyStatusIn, request: Request, db: Session = Depends(get_db)):
    company = db.get(Company, company_id)
    if company is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Company not found.")
    company.status = body.status
    db.commit()
    audit.record(db, f"company.{body.status}", request=request, target=company_id)
    return {"id": company.id, "status": company.status}


@router.get("/audit")
def audit_log(limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0), action: str | None = None,
              db: Session = Depends(get_db)):
    query = select(AuditLog).order_by(AuditLog.id.desc())
    if action:
        query = query.where(AuditLog.action.startswith(action))
    return [{"id": e.id, "at": e.created_at, "actor": e.actor, "company_id": e.company_id, "action": e.action,
             "target": e.target, "ip": e.ip, "detail": e.detail}
            for e in db.scalars(query.offset(offset).limit(limit))]

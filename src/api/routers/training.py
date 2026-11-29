from __future__ import annotations

import pandas as pd
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..db import get_db
from ..models import TrainingJob, TrainingUpload
from ..registry import check_task, save_version
from ..schemas import SaveRunIn, SchemaIn, TrainIn
from ..security import Principal, require_admin, upload_limiter
from ..storage import sha256_bytes
from ..training import (ALGORITHMS, delete_upload_files, load_upload_frame, preview, quality_report, run_metadata,
                        store_upload, submit_job, suggest_schema)
from ..uploads import parse_table, read_upload_bytes
from .models import version_out

router = APIRouter(prefix="/api/training", tags=["training"], dependencies=[Depends(require_admin)])


def upload_out(upload: TrainingUpload, frame: pd.DataFrame | None = None) -> dict:
    out = {"id": upload.id, "task": upload.task, "filename": upload.filename, "rows": upload.rows,
           "columns": upload.columns, "created_at": upload.created_at, "created_by": upload.created_by,
           "schema": upload.schema}
    if frame is not None:
        out["preview"] = preview(frame)
        out["quality"] = quality_report(frame)
    return out


def job_out(job: TrainingJob, full: bool = True) -> dict:
    out = {"id": job.id, "task": job.task, "upload_id": job.upload_id, "status": job.status,
           "progress": job.progress, "message": job.message, "params": job.params,
           "created_at": job.created_at, "finished_at": job.finished_at, "created_by": job.created_by}
    if full and job.result:
        result = dict(job.result)
        result["runs"] = [{k: v for k, v in r.items() if k not in ("model_path", "sha256", "input_contract")}
                          for r in result.get("runs", [])]
        out["result"] = result
    return out


@router.get("/algorithms")
def algorithms():
    return ALGORITHMS


@router.post("/uploads", status_code=status.HTTP_201_CREATED)
async def create_upload(request: Request, task: str = Form(...), file: UploadFile = File(...),
                        principal: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    check_task(task)
    upload_limiter.hit(f"upload:{principal.user.id}")
    data = await read_upload_bytes(file)
    frame = parse_table(data, file.filename or "upload.csv")
    if len(frame) < 100:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Training needs at least 100 rows; received {len(frame)}.")
    upload = store_upload(db, task, file.filename or "upload", sha256_bytes(data), frame, principal.user.email)
    db.commit()
    audit.record(db, "training.upload", request=request, target=upload.id,
                 detail={"task": task, "file": upload.filename, "rows": upload.rows})
    return upload_out(upload, frame)


@router.get("/uploads")
def list_uploads(task: str | None = None, db: Session = Depends(get_db)):
    query = select(TrainingUpload).order_by(TrainingUpload.created_at.desc()).limit(50)
    if task:
        query = query.where(TrainingUpload.task == check_task(task))
    return [upload_out(u) for u in db.scalars(query)]


@router.get("/uploads/{upload_id}")
def get_upload(upload_id: str, db: Session = Depends(get_db)):
    upload = db.get(TrainingUpload, upload_id) or _404("Upload")
    return upload_out(upload, load_upload_frame(upload))


@router.post("/uploads/{upload_id}/schema")
def reanalyse(upload_id: str, body: SchemaIn, db: Session = Depends(get_db)):
    """Re-run schema detection with the admin's column descriptions as context."""
    upload = db.get(TrainingUpload, upload_id) or _404("Upload")
    upload.schema = suggest_schema(upload.task, load_upload_frame(upload), body.column_meanings)
    db.commit()
    return upload.schema


@router.delete("/uploads/{upload_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_upload(upload_id: str, request: Request, db: Session = Depends(get_db)):
    upload = db.get(TrainingUpload, upload_id) or _404("Upload")
    if db.scalar(select(TrainingJob).where(TrainingJob.upload_id == upload_id, TrainingJob.status.in_(("queued", "running")))):
        raise HTTPException(status.HTTP_409_CONFLICT, "A training job is still using this upload.")
    delete_upload_files(upload)
    db.delete(upload)
    db.commit()
    audit.record(db, "training.upload_deleted", request=request, target=upload_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/uploads/{upload_id}/template")
def upload_template(upload_id: str, db: Session = Depends(get_db)):
    upload = db.get(TrainingUpload, upload_id) or _404("Upload")
    columns = [c["name"] for c in upload.schema.get("columns", [])]
    data = pd.DataFrame(columns=columns).to_csv(index=False).encode()
    return Response(data, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{upload.task}_template.csv"'})


@router.post("/jobs", status_code=status.HTTP_202_ACCEPTED)
def start_job(body: TrainIn, request: Request, principal: Principal = Depends(require_admin),
              db: Session = Depends(get_db)):
    upload = db.get(TrainingUpload, body.upload_id) or _404("Upload")
    columns = {c["name"] for c in upload.schema.get("columns", [])}
    unknown = [c for c in [body.target, *body.features, *body.series_columns, *([body.date_column] if body.date_column else [])]
               if c not in columns]
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown column(s): " + ", ".join(unknown))
    if body.target in body.features:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "The target column cannot also be a feature.")
    if upload.task == "forecast" and not (body.date_column or upload.schema.get("date_column")):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Select the date column.")
    bad = [a for a in body.algorithms if a not in ALGORITHMS[upload.task]]
    if bad:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unsupported algorithm(s): " + ", ".join(bad))
    running = db.scalar(select(TrainingJob).where(TrainingJob.status.in_(("queued", "running"))).limit(1))
    if running:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Training job {running.id} is still running. Wait for it to finish.")
    meanings = {k: v.strip() for k, v in body.column_meanings.items() if k in columns and v.strip()}
    job = TrainingJob(task=upload.task, upload_id=upload.id, status="queued", message="Queued",
                      params={"target": body.target, "features": list(dict.fromkeys(body.features)),
                              "algorithms": list(dict.fromkeys(body.algorithms)), "column_meanings": meanings,
                              "date_column": body.date_column, "series_columns": list(dict.fromkeys(body.series_columns))},
                      created_by=principal.user.email)
    db.add(job)
    db.commit()
    audit.record(db, "training.started", request=request, target=job.id,
                 detail={"task": job.task, "algorithms": job.params["algorithms"]})
    submit_job(job.id)
    return job_out(job)


@router.get("/jobs")
def list_jobs(task: str | None = None, db: Session = Depends(get_db)):
    query = select(TrainingJob).order_by(TrainingJob.created_at.desc()).limit(50)
    if task:
        query = query.where(TrainingJob.task == check_task(task))
    return [job_out(j, full=False) for j in db.scalars(query)]


@router.get("/jobs/{job_id}")
def get_job(job_id: str, db: Session = Depends(get_db)):
    return job_out(db.get(TrainingJob, job_id) or _404("Job"))


@router.post("/jobs/{job_id}/save", status_code=status.HTTP_201_CREATED)
def save_run(job_id: str, body: SaveRunIn, request: Request, principal: Principal = Depends(require_admin),
             db: Session = Depends(get_db)):
    job = db.get(TrainingJob, job_id) or _404("Job")
    if job.status not in ("succeeded", "saved"):
        raise HTTPException(status.HTTP_409_CONFLICT, "The job has not finished successfully.")
    runs = job.result.get("runs", [])
    if body.run_index >= len(runs):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown run index.")
    run = runs[body.run_index]
    model, meta = run_metadata(job, run, principal.user.email)
    version = save_version(db, task=job.task, model=model, algorithm=run["algorithm"], validation=run["validation"],
                           test=run["test"], meta=meta, actor=principal.user.email, job_id=job.id,
                           activate=body.activate)
    job.status = "saved"
    db.commit()
    audit.record(db, "model.saved", request=request, target=version.id,
                 detail={"task": job.task, "algorithm": version.algorithm, "activated": body.activate})
    return version_out(version)


def _404(what: str):
    raise HTTPException(status.HTTP_404_NOT_FOUND, f"{what} not found.")


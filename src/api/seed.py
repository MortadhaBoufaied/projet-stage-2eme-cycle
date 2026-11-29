"""Train both agents from data/training and create demo company accounts.

    python -m src.api.cli seed-demo            # skips agents that already have an active model
    python -m src.api.cli seed-demo --force    # retrain and activate new versions anyway
    python -m src.api.cli seed-demo --fast     # fewer algorithms (about 1 minute)
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pandas as pd
from sqlalchemy import select

from src.services.agent_runtime import run_forecast, score_payment_risk
from src.services.narrative import narrate
from src.services.tabular_io import read_tabular_bytes

from .db import init_db, session_scope
from .models import Analysis, Company, TrainingJob, User
from .registry import active_version, model_cache, runtime_meta, save_version
from .security import Principal, hash_password, password_problem
from .settings import get_settings
from .storage import sha256_bytes
from .training import ALGORITHMS, _run_job, run_metadata, store_upload

ROOT = Path(__file__).resolve().parents[2]
TRAINING = {
    "payment_risk": ROOT / "data" / "training" / "payment_risk_train.csv",
    "forecast": ROOT / "data" / "training" / "revenue_forecast_train.csv",
}
DEMO_FILES = {
    "payment_risk": ROOT / "data" / "demo" / "payment_risk_company_invoices.csv",
    "forecast": ROOT / "data" / "demo" / "revenue_company_history.csv",
}
FAST = {"payment_risk": ["Logistic Regression", "Hist Gradient Boosting", "XGBoost"],
        "forecast": ["Ridge", "Hist Gradient Boosting", "XGBoost"]}
DEFAULT_COMPANIES = "Atlas Distribution|finance@atlas.demo|AtlasDemo2026;Carthage Retail|cfo@carthage.demo|CarthageDemo2026"


def _admin_email() -> str:
    return get_settings().admin_email or "seed@local"


def _log(message: str) -> None:
    print(f"[seed] {message}", flush=True)


def train_task(task: str, fast: bool, force: bool) -> None:
    with session_scope() as db:
        current = active_version(db, task)
        if current and not force:
            _log(f"{task}: active model {current.id} ({current.algorithm}) already present — skipped")
            return
    path = TRAINING[task]
    data = path.read_bytes()
    frame = read_tabular_bytes(data, path.name)
    actor = _admin_email()
    with session_scope() as db:
        upload = store_upload(db, task, path.name, sha256_bytes(data), frame, actor)
        schema = upload.schema
        target = schema["suggested_target"]
        features = [c for c in schema["suggested_features"] if c != target]
        params = {"target": target, "features": features,
                  "algorithms": FAST[task] if fast else ALGORITHMS[task], "column_meanings": {}}
        if task == "forecast":
            params.update(date_column=schema.get("date_column"), series_columns=schema.get("series_columns") or [])
        job = TrainingJob(task=task, upload_id=upload.id, status="queued", params=params, created_by=actor)
        db.add(job)
        db.flush()
        job_id = job.id
    _log(f"{task}: training {len(params['algorithms'])} algorithms on {len(frame):,} rows (target '{target}')…")
    started = time.time()
    _run_job(job_id)
    with session_scope() as db:
        job = db.get(TrainingJob, job_id)
        if job.status != "succeeded":
            raise SystemExit(f"{task} training failed: {job.message}")
        index = job.result["recommended_index"]
        run = job.result["runs"][index]
        model, meta = run_metadata(job, run, actor)
        version = save_version(db, task=task, model=model, algorithm=run["algorithm"], validation=run["validation"],
                               test=run["test"], meta=meta, actor=actor, job_id=job.id, activate=True)
        job.status = "saved"
        m = run["test"]
        score = (f"test PR-AUC {m.get('PR-AUC', 0):.3f}, ROC-AUC {m.get('ROC-AUC', 0):.3f}" if task == "payment_risk"
                 else f"test WAPE {m.get('WAPE', 0):.1%} vs naive {m.get('Naive WAPE', 0):.1%}")
        _log(f"{task}: activated {version.id} — {run['algorithm']} ({score}) in {time.time() - started:.0f}s")


def _companies() -> list[tuple[str, str, str]]:
    raw = os.getenv("DEMO_COMPANIES", DEFAULT_COMPANIES)
    out = []
    for item in raw.split(";"):
        parts = [p.strip() for p in item.split("|")]
        if len(parts) == 3 and all(parts):
            out.append((parts[0], parts[1].lower(), parts[2]))
    return out


def create_companies() -> list[str]:
    created = []
    with session_scope() as db:
        for name, email, password in _companies():
            problem = password_problem(password)
            if problem:
                _log(f"skipped {email}: {problem}")
                continue
            user = db.scalar(select(User).where(User.email == email))
            if user:
                continue
            company = Company(name=name)
            db.add(company)
            db.flush()
            db.add(User(email=email, password_hash=hash_password(password), role="company", company_id=company.id,
                        display_name=f"{name} finance"))
            created.append(email)
    for email in created:
        _log(f"created company user {email}")
    return [c[1] for c in _companies()]


def demo_analyses(email: str) -> None:
    """Run both agents once for the first demo company so results are visible immediately."""
    from .analyses import save_analysis

    settings = get_settings()
    with session_scope() as db:
        user = db.scalar(select(User).where(User.email == email))
        if user is None or db.scalar(select(Analysis).where(Analysis.company_id == user.company_id).limit(1)):
            return
        principal = Principal(user=user, jti="seed", expires_at=None, via_cookie=False)
        for task, path in DEMO_FILES.items():
            version = active_version(db, task)
            if version is None or not path.exists():
                continue
            model = model_cache.get(version)
            frame = read_tabular_bytes(path.read_bytes(), path.name)
            if task == "payment_risk":
                result, report, summary, _, _ = score_payment_risk(frame, model, runtime_meta(version),
                                                                   settings.risk_high_threshold, settings.risk_medium_threshold)
                alerts = []
            else:
                result, report, summary, alerts, _ = run_forecast(frame, model, runtime_meta(version), 30)
            if result is None:
                _log(f"demo {task} analysis failed validation: {report.get('issues')}")
                continue
            save_analysis(db, principal, task=task, version_id=version.id, result=result, summary=summary,
                          advice=narrate(task, summary, alerts), alerts=alerts, validation=report,
                          filename=path.name, method="upload")
            _log(f"demo {task} analysis created for {email}")


def seed(fast: bool = False, force: bool = False, analyses: bool = True) -> None:
    init_db()
    from .bootstrap import ensure_admin

    ensure_admin()
    for task in ("payment_risk", "forecast"):
        train_task(task, fast, force)
    emails = create_companies()
    if analyses and emails:
        demo_analyses(emails[0])
    _log("done")

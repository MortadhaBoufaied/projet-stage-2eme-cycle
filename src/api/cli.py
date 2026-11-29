"""Maintenance commands.

    python -m src.api.cli create-admin --email admin@example.com
    python -m src.api.cli migrate-legacy --legacy-root .
    python -m src.api.cli seed-demo [--fast] [--force]
"""
from __future__ import annotations

import argparse
import getpass
import json
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from sqlalchemy import select

from .db import init_db, session_scope
from .models import Analysis, Company, ModelVersion, User
from .registry import LEGACY_TASK
from .security import hash_password, password_problem
from .settings import get_settings
from .storage import safe_segment, sha256_file, write_frame

TASK_FROM_LEGACY = {v: k for k, v in LEGACY_TASK.items()}


def create_admin(email: str, password: str | None) -> None:
    password = password or getpass.getpass("Password: ")
    problem = password_problem(password)
    if problem:
        sys.exit(problem)
    init_db()
    with session_scope() as db:
        user = db.scalar(select(User).where(User.email == email.lower()))
        if user:
            user.password_hash, user.role, user.status = hash_password(password), "admin", "active"
            print(f"Updated administrator {email}")
        else:
            db.add(User(email=email.lower(), password_hash=hash_password(password), role="admin",
                        display_name="Platform administrator"))
            print(f"Created administrator {email}")


def _parse_time(value) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


def migrate_accounts(db, legacy_db: Path) -> None:
    if not legacy_db.exists():
        print(f"  no legacy database at {legacy_db}")
        return
    con = sqlite3.connect(f"file:{legacy_db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    companies = users = 0
    for row in con.execute("SELECT * FROM companies"):
        if db.get(Company, row["id"]) is None:
            db.add(Company(id=row["id"], name=row["name"] or row["id"], status=row["status"] or "active",
                           created_at=_parse_time(row["created_at"] if "created_at" in row.keys() else None)))
            companies += 1
    db.flush()
    for row in con.execute("SELECT * FROM users"):
        keys = row.keys()
        email = row["email"].lower()
        if db.scalar(select(User).where(User.email == email)):
            continue
        db.add(User(email=email, password_hash=row["password_hash"] if "password_hash" in keys else row["password"],
                    role=row["role"], company_id=row["company_id"] or None,
                    display_name=(row["display_name"] if "display_name" in keys else row["name"]) or "",
                    status=row["status"] if "status" in keys and row["status"] else "active",
                    created_at=_parse_time(row["created_at"] if "created_at" in keys else None)))
        users += 1
    print(f"  imported {companies} companies and {users} users (existing passwords keep working)")


def migrate_models(db, legacy_models: Path, actor: str) -> None:
    settings = get_settings()
    count = 0
    for legacy_task, task in TASK_FROM_LEGACY.items():
        task_dir = legacy_models / legacy_task
        if not task_dir.is_dir():
            continue
        active = (task_dir / "ACTIVE").read_text().strip() if (task_dir / "ACTIVE").exists() else None
        for version_dir in sorted(p for p in task_dir.iterdir() if p.is_dir()):
            model_file = version_dir / "model.joblib"
            if not model_file.exists():
                continue
            version_id = f"legacy_{safe_segment(version_dir.name)}"
            if db.get(ModelVersion, version_id):
                continue
            meta = json.loads((version_dir / "metadata.json").read_text(encoding="utf-8")) if (version_dir / "metadata.json").exists() else {}
            target = settings.models_dir / task / version_id / "model.joblib"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(model_file, target)
            db.add(ModelVersion(id=version_id, task=task, algorithm=meta.get("algorithm", "unknown"),
                                status="active" if version_dir.name == active else "archived",
                                validation_metrics=meta.get("validation_metrics", {}), test_metrics=meta.get("test_metrics", {}),
                                meta=meta, model_path=str(target), sha256=sha256_file(target), created_by=actor,
                                created_at=_parse_time(meta.get("training_timestamp")),
                                activated_at=datetime.now(timezone.utc) if version_dir.name == active else None))
            count += 1
    print(f"  imported {count} model versions")


def migrate_analyses(db, workspaces: Path) -> None:
    settings = get_settings()
    count = 0
    if not workspaces.is_dir():
        return
    for company_dir in workspaces.iterdir():
        if not company_dir.is_dir() or db.get(Company, company_dir.name) is None:
            continue
        for folder in company_dir.iterdir():
            meta_file, result_file = folder / "metadata.json", folder / "result.csv"
            if not (meta_file.exists() and result_file.exists()):
                continue
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            task = TASK_FROM_LEGACY.get(meta.get("task"), meta.get("task"))
            frame = pd.read_csv(result_file)
            analysis = Analysis(company_id=company_dir.name, task=task, model_version_id=str(meta.get("model_version", "")),
                                input_method=meta.get("input_method", "upload"), records=int(meta.get("records", len(frame))),
                                summary=meta.get("summary") or {}, advice=meta.get("slm") or {}, result_path="",
                                created_by="legacy", created_at=_parse_time(meta.get("date")))
            db.add(analysis)
            db.flush()
            path = settings.analyses_dir / safe_segment(company_dir.name) / safe_segment(analysis.id) / "result.pkl.gz"
            write_frame(path, frame)
            analysis.result_path = str(path)
            count += 1
    print(f"  imported {count} analyses")


def migrate_legacy(root: Path) -> None:
    init_db()
    with session_scope() as db:
        print("Accounts:")
        migrate_accounts(db, root / "data" / "platform.db")
        print("Models:")
        migrate_models(db, root / "artifacts" / "models", "legacy-migration")
        print("Analyses:")
        migrate_analyses(db, root / "artifacts" / "workspaces")
    print("Done. The legacy files were read only and left in place.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m src.api.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    admin = sub.add_parser("create-admin", help="Create or reset an administrator account")
    admin.add_argument("--email", required=True)
    admin.add_argument("--password", help="Omit to be prompted")
    legacy = sub.add_parser("migrate-legacy", help="Import users, models and analyses from the Streamlit version")
    legacy.add_argument("--legacy-root", default=".", type=Path, help="Folder containing data/ and artifacts/")
    demo = sub.add_parser("seed-demo", help="Train both agents from data/training and create demo company accounts")
    demo.add_argument("--fast", action="store_true", help="Train three algorithms per agent instead of six")
    demo.add_argument("--force", action="store_true", help="Retrain even if an active model exists")
    demo.add_argument("--no-analyses", action="store_true", help="Do not run the first demo analyses")
    args = parser.parse_args(argv)
    if args.command == "create-admin":
        create_admin(args.email, args.password)
    elif args.command == "seed-demo":
        from .seed import seed
        seed(fast=args.fast, force=args.force, analyses=not args.no_analyses)
    else:
        migrate_legacy(args.legacy_root.resolve())


if __name__ == "__main__":
    main()

from __future__ import annotations

import logging

from sqlalchemy import select

from .db import init_db, session_scope
from .models import User
from .security import hash_password, password_problem, verify_password
from .settings import get_settings
from .training import recover_interrupted_jobs

log = logging.getLogger("finance.bootstrap")

DEFAULT_EXAMPLE_PASSWORD = "ChangeMeNow!2026"


def ensure_admin() -> None:
    settings = get_settings()
    with session_scope() as db:
        if not settings.admin_email or not settings.admin_password:
            if db.scalar(select(User).where(User.role == "admin").limit(1)) is None:
                log.warning("No administrator exists. Set ADMIN_EMAIL and ADMIN_PASSWORD, or run "
                            "`python -m src.api.cli create-admin`.")
            return
        if settings.admin_password == DEFAULT_EXAMPLE_PASSWORD:
            log.warning("ADMIN_PASSWORD is still the example value from .env.example. Change it.")
        problem = password_problem(settings.admin_password)
        if problem:
            log.warning("ADMIN_PASSWORD is weak: %s", problem)
        user = db.scalar(select(User).where(User.email == settings.admin_email))
        if user is None:
            db.add(User(email=settings.admin_email, password_hash=hash_password(settings.admin_password),
                        role="admin", display_name="Platform administrator"))
            log.info("Created administrator %s", settings.admin_email)
        elif user.role == "admin" and not verify_password(settings.admin_password, user.password_hash):
            # Keep the account in sync with the environment, as the Streamlit app did.
            user.password_hash = hash_password(settings.admin_password)


def startup() -> None:
    init_db()
    ensure_admin()
    recover_interrupted_jobs()

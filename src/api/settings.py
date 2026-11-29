"""Runtime configuration, read once from the environment (and `.env`)."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from src.config import DATA_ROOT, ROOT  # noqa: F401  (loads .env on import)


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _jwt_secret(data_root: Path) -> str:
    """Use JWT_SECRET when set; otherwise keep a generated secret in the data root.

    The generated file keeps sessions valid across restarts in development. Set
    JWT_SECRET explicitly in production so it is managed with other secrets.
    """
    value = os.getenv("JWT_SECRET", "").strip()
    if value:
        return value
    path = data_root / ".jwt_secret"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    value = secrets.token_urlsafe(64)
    path.write_text(value, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return value


@dataclass(frozen=True)
class Settings:
    data_root: Path
    database_url: str
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    session_minutes: int = 480
    cookie_secure: bool = False
    admin_email: str = ""
    admin_password: str = ""
    allow_signup: bool = True
    max_upload_mb: int = 500
    login_max_attempts: int = 5
    login_lock_minutes: int = 15
    risk_high_threshold: float = 0.65
    risk_medium_threshold: float = 0.35
    slm_endpoint: str = ""
    slm_model: str = "qwen2.5:1.5b"
    trusted_hosts: list[str] = field(default_factory=lambda: ["*"])

    @property
    def models_dir(self) -> Path:
        return self.data_root / "models"

    @property
    def analyses_dir(self) -> Path:
        return self.data_root / "analyses"

    @property
    def uploads_dir(self) -> Path:
        return self.data_root / "uploads"

    @property
    def jobs_dir(self) -> Path:
        return self.data_root / "jobs"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    root = DATA_ROOT
    root.mkdir(parents=True, exist_ok=True)
    database_url = os.getenv("DATABASE_URL", "").strip() or f"sqlite:///{(root / 'platform.db').as_posix()}"
    settings = Settings(
        data_root=root,
        database_url=database_url,
        jwt_secret=_jwt_secret(root),
        session_minutes=_int("SESSION_MINUTES", 480),
        cookie_secure=_bool("COOKIE_SECURE", False),
        admin_email=os.getenv("ADMIN_EMAIL", "").strip().lower(),
        admin_password=os.getenv("ADMIN_PASSWORD", ""),
        allow_signup=_bool("ALLOW_SIGNUP", True),
        max_upload_mb=_int("MAX_UPLOAD_MB", 500),
        login_max_attempts=_int("LOGIN_MAX_ATTEMPTS", 5),
        login_lock_minutes=_int("LOGIN_LOCK_MINUTES", 15),
        risk_high_threshold=_float("RISK_HIGH_THRESHOLD", 0.65),
        risk_medium_threshold=_float("RISK_MEDIUM_THRESHOLD", 0.35),
        slm_endpoint=os.getenv("SLM_ENDPOINT", "").strip(),
        slm_model=os.getenv("SLM_MODEL", "qwen2.5:1.5b"),
        trusted_hosts=[h.strip() for h in os.getenv("TRUSTED_HOSTS", "*").split(",") if h.strip()],
    )
    for path in (settings.models_dir, settings.analyses_dir, settings.uploads_dir, settings.jobs_dir):
        path.mkdir(parents=True, exist_ok=True)
    return settings

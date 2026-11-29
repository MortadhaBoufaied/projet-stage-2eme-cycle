"""Authentication, authorisation, CSRF protection and rate limiting."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .db import get_db
from .models import RevokedToken, User
from .settings import get_settings

ACCESS_COOKIE = "fin_access"
CSRF_COOKIE = "fin_csrf"
CSRF_HEADER = "x-csrf-token"
PBKDF2_ITERATIONS = 600_000
LEGACY_ITERATIONS = 250_000
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


# ── Passwords ─────────────────────────────────────────────────────────
def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ITERATIONS).hex()
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    """Verify current hashes and the Streamlit-era `salt:hex` format."""
    try:
        if stored.startswith("pbkdf2_sha256$"):
            _, iterations, salt, digest = stored.split("$", 3)
            rounds = int(iterations)
        else:
            salt, digest = stored.split(":", 1)
            rounds = LEGACY_ITERATIONS
        candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), rounds).hex()
        return hmac.compare_digest(candidate, digest)
    except (ValueError, TypeError):
        return False


def needs_rehash(stored: str) -> bool:
    return not stored.startswith(f"pbkdf2_sha256${PBKDF2_ITERATIONS}$")


def password_problem(password: str) -> str | None:
    if len(password) < 10:
        return "Password must contain at least 10 characters."
    if len(password) > 256:
        return "Password is too long."
    classes = sum(bool(any(test(c) for c in password)) for test in (str.islower, str.isupper, str.isdigit))
    if classes < 2:
        return "Use at least two of: lowercase letters, uppercase letters, digits."
    return None


# ── Tokens ────────────────────────────────────────────────────────────
@dataclass
class Principal:
    user: User
    jti: str
    expires_at: datetime
    via_cookie: bool

    @property
    def is_admin(self) -> bool:
        return self.user.role == "admin"


def create_access_token(user: User) -> tuple[str, datetime]:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=settings.session_minutes)
    payload = {
        "sub": user.id,
        "role": user.role,
        "cid": user.company_id,
        "jti": secrets.token_hex(16),
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
        "iss": "finance-ai-platform",
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm), expires


def decode_token(token: str) -> dict:
    settings = get_settings()
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        issuer="finance-ai-platform",
        options={"require": ["exp", "sub", "jti"]},
    )


def set_auth_cookies(response: Response, token: str, expires: datetime) -> str:
    settings = get_settings()
    max_age = int((expires - datetime.now(timezone.utc)).total_seconds())
    csrf = secrets.token_urlsafe(32)
    response.set_cookie(ACCESS_COOKIE, token, max_age=max_age, httponly=True, secure=settings.cookie_secure,
                        samesite="strict", path="/")
    # Readable by the page's JS so it can echo it in the X-CSRF-Token header.
    response.set_cookie(CSRF_COOKIE, csrf, max_age=max_age, httponly=False, secure=settings.cookie_secure,
                        samesite="strict", path="/")
    return csrf


def clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


def revoke(db: Session, jti: str, expires_at: datetime) -> None:
    if db.get(RevokedToken, jti) is None:
        db.add(RevokedToken(jti=jti, expires_at=expires_at))
    db.execute(delete(RevokedToken).where(RevokedToken.expires_at < datetime.now(timezone.utc)))
    db.commit()


def _extract_token(request: Request) -> tuple[str | None, bool]:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip(), False
    return request.cookies.get(ACCESS_COOKIE), True


def resolve_principal(request: Request, db: Session) -> Principal | None:
    token, via_cookie = _extract_token(request)
    if not token:
        return None
    try:
        payload = decode_token(token)
    except jwt.PyJWTError:
        return None
    if db.get(RevokedToken, payload["jti"]) is not None:
        return None
    user = db.get(User, payload["sub"])
    if user is None or user.status != "active":
        return None
    if user.role == "company" and (user.company is None or user.company.status != "active"):
        return None
    expires = datetime.fromtimestamp(payload["exp"], tz=timezone.utc)
    return Principal(user=user, jti=payload["jti"], expires_at=expires, via_cookie=via_cookie)


def _check_csrf(request: Request, principal: Principal) -> None:
    """Cookie-authenticated writes must echo the CSRF cookie (double-submit)."""
    if not principal.via_cookie or request.method not in UNSAFE_METHODS:
        return
    cookie = request.cookies.get(CSRF_COOKIE, "")
    header = request.headers.get(CSRF_HEADER, "")
    if not cookie or not hmac.compare_digest(cookie, header):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing or invalid CSRF token.")


def current_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    principal = resolve_principal(request, db)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication required.",
                            headers={"WWW-Authenticate": "Bearer"})
    _check_csrf(request, principal)
    request.state.principal = principal
    return principal


def require_admin(principal: Principal = Depends(current_principal)) -> Principal:
    if not principal.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator access required.")
    return principal


def require_company(principal: Principal = Depends(current_principal)) -> Principal:
    if principal.user.role != "company" or not principal.user.company_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Company workspace access required.")
    return principal


# ── Rate limiting ─────────────────────────────────────────────────────
class RateLimiter:
    """In-process sliding-window limiter. Use a shared store (Redis) when running several workers."""

    def __init__(self, limit: int, window_seconds: int):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                retry = int(self.window - (now - hits[0])) + 1
                raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again later.",
                                    headers={"Retry-After": str(retry)})
            hits.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


auth_limiter = RateLimiter(limit=20, window_seconds=300)
upload_limiter = RateLimiter(limit=60, window_seconds=300)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def get_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email.strip().lower()))

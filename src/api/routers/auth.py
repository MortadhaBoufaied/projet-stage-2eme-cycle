from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from .. import audit
from ..db import get_db
from ..models import Company, User
from ..schemas import AuthOut, LoginIn, PasswordChangeIn, SignupIn, UserOut
from ..security import (Principal, auth_limiter, clear_auth_cookies, client_ip, create_access_token,
                        current_principal, get_user_by_email, hash_password, needs_rehash, password_problem,
                        resolve_principal, revoke, set_auth_cookies, verify_password)
from ..settings import get_settings

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Equalise timing between unknown e-mails and wrong passwords.
_DUMMY_HASH = hash_password("timing-equaliser-Pw1")


def user_out(user: User) -> UserOut:
    out = UserOut.model_validate(user)
    out.company_name = user.company.name if user.company else None
    return out


def _issue(response: Response, user: User) -> AuthOut:
    token, expires = create_access_token(user)
    set_auth_cookies(response, token, expires)
    return AuthOut(user=user_out(user), access_token=token, expires_at=expires)


@router.post("/login", response_model=AuthOut)
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    settings = get_settings()
    auth_limiter.hit(f"login:{client_ip(request)}")
    user = get_user_by_email(db, body.email)
    now = datetime.now(timezone.utc)
    generic = HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password.")
    if user is None:
        verify_password(body.password, _DUMMY_HASH)
        audit.record(db, "auth.login_failed", request=request, actor=body.email, detail={"reason": "unknown_user"})
        raise generic
    locked = user.locked_until
    if locked is not None and locked.tzinfo is None:
        locked = locked.replace(tzinfo=timezone.utc)
    if locked and locked > now:
        raise HTTPException(status.HTTP_423_LOCKED, "Account temporarily locked after repeated failed sign-ins. Try again later.")
    if not verify_password(body.password, user.password_hash):
        user.failed_logins = (user.failed_logins or 0) + 1
        if user.failed_logins >= settings.login_max_attempts:
            user.locked_until = now + timedelta(minutes=settings.login_lock_minutes)
            user.failed_logins = 0
        audit.record(db, "auth.login_failed", request=request, actor=user.email, company_id=user.company_id,
                     detail={"reason": "bad_password"})
        raise generic
    if user.status != "active" or (user.role == "company" and (user.company is None or user.company.status != "active")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This account is suspended. Contact the platform administrator.")
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    user.failed_logins, user.locked_until, user.last_login_at = 0, None, now
    db.commit()
    out = _issue(response, user)
    audit.record(db, "auth.login", request=request, actor=user.email, company_id=user.company_id)
    return out


@router.post("/signup", response_model=AuthOut, status_code=status.HTTP_201_CREATED)
def signup(body: SignupIn, request: Request, response: Response, db: Session = Depends(get_db)):
    if not get_settings().allow_signup:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Self-service sign-up is disabled.")
    auth_limiter.hit(f"signup:{client_ip(request)}")
    problem = password_problem(body.password)
    if problem:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, problem)
    if get_user_by_email(db, body.email):
        raise HTTPException(status.HTTP_409_CONFLICT, "An account already exists for this email.")
    company = Company(name=body.company)
    db.add(company)
    db.flush()
    user = User(email=body.email, password_hash=hash_password(body.password), role="company",
                company_id=company.id, display_name=body.name, last_login_at=datetime.now(timezone.utc))
    db.add(user)
    db.commit()
    db.refresh(user)
    out = _issue(response, user)
    audit.record(db, "company.created", request=request, actor=user.email, company_id=company.id, target=company.id,
                 detail={"company": company.name})
    return out


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def logout(request: Request, db: Session = Depends(get_db)):
    principal = resolve_principal(request, db)
    if principal is not None:
        revoke(db, principal.jti, principal.expires_at)
        audit.record(db, "auth.logout", actor=principal.user.email, company_id=principal.user.company_id,
                     request=request)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_auth_cookies(response)
    return response


@router.get("/me", response_model=UserOut)
def me(principal: Principal = Depends(current_principal)):
    return user_out(principal.user)


@router.post("/password", response_model=AuthOut)
def change_password(body: PasswordChangeIn, request: Request, response: Response,
                    principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    user = db.get(User, principal.user.id)
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect.")
    problem = password_problem(body.new_password)
    if problem:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, problem)
    user.password_hash = hash_password(body.new_password)
    db.commit()
    revoke(db, principal.jti, principal.expires_at)
    audit.record(db, "auth.password_changed", request=request)
    return _issue(response, user)

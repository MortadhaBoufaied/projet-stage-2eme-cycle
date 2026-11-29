"""Server-rendered page shells. Data is loaded by the page scripts from the JSON API."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from ..db import SessionLocal, get_db
from ..security import resolve_principal
from ..settings import get_settings

templates = Jinja2Templates(directory=Path(__file__).resolve().parents[1] / "templates")
router = APIRouter(include_in_schema=False)

ADMIN_NAV = [
    ("/admin", "Overview", "grid"),
    ("/admin/training", "Training & evaluation", "flask"),
    ("/admin/models", "Model registry", "layers"),
    ("/admin/analyses", "All analyses", "list"),
    ("/admin/companies", "Companies", "building"),
    ("/admin/audit", "Audit log", "shield"),
]
COMPANY_NAV = [
    ("/app", "Overview", "grid"),
    ("/app/payment-risk", "Payment risk agent", "alert"),
    ("/app/forecast", "Forecast agent", "trend"),
    ("/app/history", "Analysis history", "list"),
]


def _render(request: Request, template: str, principal, **context):
    nav = ADMIN_NAV if principal and principal.is_admin else COMPANY_NAV
    return templates.TemplateResponse(request, template, {
        "user": principal.user if principal else None, "nav": nav, "path": request.url.path,
        "allow_signup": get_settings().allow_signup, **context})


def _page(template: str, role: str | None, title: str, script: str | None = None):
    def view(request: Request, db: Session = Depends(get_db)):
        principal = resolve_principal(request, db)
        if principal is None:
            return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
        if role == "admin" and not principal.is_admin:
            return RedirectResponse("/app", status_code=303)
        if role == "company" and principal.is_admin:
            return RedirectResponse("/admin", status_code=303)
        return _render(request, template, principal, title=title, script=script,
                       params=dict(request.path_params))
    return view


@router.get("/", response_class=HTMLResponse)
def home(request: Request, db: Session = Depends(get_db)):
    principal = resolve_principal(request, db)
    if principal is None:
        return RedirectResponse("/login", status_code=303)
    return RedirectResponse("/admin" if principal.is_admin else "/app", status_code=303)


@router.get("/login", response_class=HTMLResponse)
def login(request: Request, db: Session = Depends(get_db)):
    if resolve_principal(request, db) is not None:
        return RedirectResponse("/", status_code=303)
    return _render(request, "auth.html", None, title="Sign in", mode="login", script="auth.js")


@router.get("/signup", response_class=HTMLResponse)
def signup(request: Request, db: Session = Depends(get_db)):
    if resolve_principal(request, db) is not None:
        return RedirectResponse("/", status_code=303)
    return _render(request, "auth.html", None, title="Create workspace", mode="signup", script="auth.js")


PAGES = [
    ("/admin", "admin_overview.html", "admin", "Overview", "admin-overview.js"),
    ("/admin/training", "training.html", "admin", "Training & evaluation", "training.js"),
    ("/admin/models", "registry.html", "admin", "Model registry", "registry.js"),
    ("/admin/analyses", "analyses.html", "admin", "All analyses", "analyses.js"),
    ("/admin/companies", "companies.html", "admin", "Companies", "companies.js"),
    ("/admin/audit", "audit.html", "admin", "Audit log", "audit.js"),
    ("/app", "company_overview.html", "company", "Overview", "company-overview.js"),
    ("/app/payment-risk", "payment_risk.html", "company", "Payment risk agent", "payment-risk.js"),
    ("/app/forecast", "forecast.html", "company", "Forecast agent", "forecast.js"),
    ("/app/history", "analyses.html", "company", "Analysis history", "analyses.js"),
    ("/analyses/{analysis_id}", "analysis.html", None, "Analysis results", "analysis.js"),
    ("/account", "account.html", None, "Account", "account.js"),
]
for _path, _template, _role, _title, _script in PAGES:
    router.add_api_route(_path, _page(_template, _role, _title, _script), methods=["GET"], response_class=HTMLResponse)


def not_found(request: Request):
    db = SessionLocal()
    try:
        principal = resolve_principal(request, db)
        response = _render(request, "not_found.html", principal, title="Not found", script=None)
        response.status_code = 404
        return response
    finally:
        db.close()

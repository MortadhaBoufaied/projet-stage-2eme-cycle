from __future__ import annotations

from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from .models import AuditLog


def record(db: Session, action: str, *, request: Request | None = None, actor: str = "", company_id: str | None = None,
           target: str = "", detail: dict[str, Any] | None = None, commit: bool = True) -> None:
    principal = getattr(getattr(request, "state", None), "principal", None) if request is not None else None
    if principal is not None:
        actor = actor or principal.user.email
        company_id = company_id or principal.user.company_id
    ip = request.client.host if request is not None and request.client else ""
    db.add(AuditLog(actor=actor, company_id=company_id, action=action, target=target, ip=ip, detail=detail or {}))
    if commit:
        db.commit()

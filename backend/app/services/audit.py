from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import AuditLog


def log_event(
    db: Session,
    *,
    action: str,
    client_id: str | None = None,
    admin_user_id: str | None = None,
    inn: str | None = None,
    document_id: str | None = None,
    details: dict | None = None,
) -> None:
    db.add(
        AuditLog(
            client_id=client_id,
            admin_user_id=admin_user_id,
            inn=inn,
            action=action,
            document_id=document_id,
            details=details,
        )
    )

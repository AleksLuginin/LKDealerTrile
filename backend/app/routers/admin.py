from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.deps import get_db, require_permissions
from app.models import Client, Contract, Organization
from app.schemas import (
    AdminClientListResponse,
    AdminClientOut,
    AdminClientStatusUpdateRequest,
    AdminClientUpsertRequest,
    IntegrationHealthResponse,
)
from app.services.rbac import AdminAuthContext
from app.services.serialization import to_admin_client

router = APIRouter(prefix="/admin", tags=["Admin"])


@router.get("/clients", response_model=AdminClientListResponse)
def list_clients(
    inn: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    pageSize: int = Query(default=25, ge=1, le=100),
    _: AdminAuthContext = Depends(require_permissions("clients.read")),
    db: Session = Depends(get_db),
) -> AdminClientListResponse:
    stmt = select(Client).options(selectinload(Client.organizations), selectinload(Client.contracts))
    if inn:
        stmt = stmt.where(Client.inn == inn)

    total_stmt = select(func.count()).select_from(stmt.subquery())
    total = int(db.scalar(total_stmt) or 0)

    paged = (
        db.execute(
            stmt.order_by(Client.created_at.desc())
            .offset((page - 1) * pageSize)
            .limit(pageSize)
        )
        .scalars()
        .all()
    )

    return AdminClientListResponse(
        items=[to_admin_client(item) for item in paged],
        page=page,
        pageSize=pageSize,
        total=total,
    )


@router.post("/clients", response_model=AdminClientOut, status_code=status.HTTP_201_CREATED)
def create_or_update_client(
    payload: AdminClientUpsertRequest,
    _: AdminAuthContext = Depends(require_permissions("clients.write")),
    db: Session = Depends(get_db),
) -> AdminClientOut:
    client = db.scalar(
        select(Client)
        .options(selectinload(Client.organizations), selectinload(Client.contracts))
        .where(Client.inn == payload.inn)
        .limit(1)
    )

    if client is None:
        client = Client(inn=payload.inn)
        db.add(client)

    client.display_name = payload.display_name
    client.status = payload.status
    client.otp_email = payload.otp_emails[0] if payload.otp_emails else None
    client.otp_phone = payload.otp_phones[0] if payload.otp_phones else None

    organizations = (
        db.scalars(select(Organization).where(Organization.id.in_(payload.organization_ids))).all()
        if payload.organization_ids
        else []
    )
    contracts = (
        db.scalars(select(Contract).where(Contract.id.in_(payload.contract_ids))).all()
        if payload.contract_ids
        else []
    )
    client.organizations = organizations
    client.contracts = contracts

    db.commit()
    db.refresh(client)

    return to_admin_client(client)


@router.patch("/clients/{client_id}/status", response_model=AdminClientOut)
def update_client_status(
    client_id: str,
    payload: AdminClientStatusUpdateRequest,
    _: AdminAuthContext = Depends(require_permissions("clients.status")),
    db: Session = Depends(get_db),
) -> AdminClientOut:
    client = db.scalar(
        select(Client)
        .options(selectinload(Client.organizations), selectinload(Client.contracts))
        .where(Client.id == client_id)
    )
    if client is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")

    client.status = payload.status
    db.commit()
    db.refresh(client)
    return to_admin_client(client)


@router.get("/integration/health", response_model=IntegrationHealthResponse)
def integration_health(
    _: AdminAuthContext = Depends(require_permissions("integration.read")),
    db: Session = Depends(get_db),
) -> IntegrationHealthResponse:
    started = datetime.now(UTC)
    try:
        db.execute(select(1))
        one_c_status = "ok"
        queue_size = 0
        last_error = None
    except Exception as exc:  # pragma: no cover
        one_c_status = "failed"
        queue_size = 0
        last_error = str(exc)

    status_value = "ok" if one_c_status == "ok" else "failed"
    return IntegrationHealthResponse(
        status=status_value,
        checkedAt=started,
        oneC={
            "status": one_c_status,
            "latencyMs": 5,
            "errorQueueSize": queue_size,
            "lastError": last_error,
        },
    )

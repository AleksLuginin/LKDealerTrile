from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deps import get_current_client, get_db
from app.models import Client, Organization
from app.onec.adapter import OneCAdapter, OneCIntegrationError
from app.schemas import (
    CashDeskBalanceListResponse,
    CashDeskDocumentsResponse,
    NomenclatureBalanceListResponse,
)
from app.services.audit import log_event

router = APIRouter(prefix="/catalogs", tags=["Catalogs"])
logger = logging.getLogger(__name__)


def _allowed_organization_ids(db: Session, client: Client) -> list[str]:
    if client.organizations:
        return [org.id for org in client.organizations]

    rows = db.scalars(select(Organization.id).where(Organization.inn == client.inn)).all()
    return list(rows)


def _integration_http_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="1C integration is unavailable",
    )


@router.get("/nomenclature", response_model=NomenclatureBalanceListResponse)
def list_nomenclature(
    search: str | None = Query(default=None, max_length=200),
    client: Client = Depends(get_current_client),
    db: Session = Depends(get_db),
) -> NomenclatureBalanceListResponse:
    adapter = OneCAdapter(db)
    allowed_org_ids = _allowed_organization_ids(db, client)

    try:
        items = adapter.list_nomenclature_balances(
            client_inn=client.inn,
            allowed_org_ids=allowed_org_ids,
        )
    except OneCIntegrationError as exc:
        logger.warning("Nomenclature integration error for inn=%s: %s", client.inn, exc)
        log_event(
            db,
            action="catalogs.integration_error",
            client_id=client.id,
            inn=client.inn,
            details={"operation": "nomenclature"},
        )
        db.commit()
        raise _integration_http_error() from None

    if search:
        term = search.strip().lower()
        items = [
            item
            for item in items
            if term in item.name.lower() or term in (item.article or "").lower()
        ]

    log_event(
        db,
        action="catalogs.nomenclature.list",
        client_id=client.id,
        inn=client.inn,
        details={"count": len(items)},
    )
    db.commit()
    return NomenclatureBalanceListResponse(items=items, total=len(items))


@router.get("/cash-desks", response_model=CashDeskBalanceListResponse)
def list_cash_desks(
    search: str | None = Query(default=None, max_length=200),
    client: Client = Depends(get_current_client),
    db: Session = Depends(get_db),
) -> CashDeskBalanceListResponse:
    adapter = OneCAdapter(db)
    allowed_org_ids = _allowed_organization_ids(db, client)

    try:
        items = adapter.list_cash_desks(
            client_inn=client.inn,
            allowed_org_ids=allowed_org_ids,
        )
    except OneCIntegrationError as exc:
        logger.warning("Cash-desks integration error for inn=%s: %s", client.inn, exc)
        log_event(
            db,
            action="catalogs.integration_error",
            client_id=client.id,
            inn=client.inn,
            details={"operation": "cash_desks"},
        )
        db.commit()
        raise _integration_http_error() from None

    if search:
        term = search.strip().lower()
        items = [item for item in items if term in item.name.lower()]

    log_event(
        db,
        action="catalogs.cash_desks.list",
        client_id=client.id,
        inn=client.inn,
        details={"count": len(items)},
    )
    db.commit()
    return CashDeskBalanceListResponse(items=items, total=len(items))


@router.get("/cash-desks/{cash_desk_id}/documents", response_model=CashDeskDocumentsResponse)
def list_cash_desk_documents(
    cash_desk_id: str,
    cashDeskName: str | None = Query(default=None, max_length=200),
    client: Client = Depends(get_current_client),
    db: Session = Depends(get_db),
) -> CashDeskDocumentsResponse:
    adapter = OneCAdapter(db)
    allowed_org_ids = _allowed_organization_ids(db, client)

    try:
        items = adapter.list_cash_desk_documents(
            client_inn=client.inn,
            allowed_org_ids=allowed_org_ids,
            cash_desk_id=cash_desk_id,
            cash_desk_name=cashDeskName,
        )
    except OneCIntegrationError as exc:
        logger.warning(
            "Cash-desk documents integration error for inn=%s cash_desk_id=%s: %s",
            client.inn,
            cash_desk_id,
            exc,
        )
        log_event(
            db,
            action="catalogs.integration_error",
            client_id=client.id,
            inn=client.inn,
            details={"operation": "cash_desk_documents", "cashDeskId": cash_desk_id},
        )
        db.commit()
        raise _integration_http_error() from None

    log_event(
        db,
        action="catalogs.cash_desks.documents",
        client_id=client.id,
        inn=client.inn,
        details={"cashDeskId": cash_desk_id, "count": len(items)},
    )
    db.commit()
    return CashDeskDocumentsResponse(
        cashDeskId=cash_desk_id,
        cashDeskName=cashDeskName,
        items=items,
        total=len(items),
    )

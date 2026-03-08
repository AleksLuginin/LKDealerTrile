from __future__ import annotations

import logging
import re
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deps import get_current_client, get_db
from app.models import Client, DocStatus, DocType, Organization
from app.onec.adapter import DocumentFilters, OneCAdapter, OneCIntegrationError
from app.schemas import DocumentDetails, DocumentListResponse
from app.services.audit import log_event

router = APIRouter(prefix="/docs", tags=["Documents"])
logger = logging.getLogger(__name__)


ALLOWED_PRINT_FORMS = {"invoice", "torg12", "upd", "act", "sf"}
ALLOWED_EXPORT_FORMATS = {"xlsx", "csv"}


def _ascii_filename(value: str, *, fallback: str = "download") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._-")
    return cleaned or fallback


def _attachment_content_disposition(file_name: str) -> str:
    ascii_name = _ascii_filename(file_name)
    encoded_name = quote(file_name, safe="")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded_name}'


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


@router.get("", response_model=DocumentListResponse)
def list_documents(
    type: DocType | None = Query(default=None),
    status: DocStatus | None = Query(default=None),
    dateFrom: date | None = Query(default=None),
    dateTo: date | None = Query(default=None),
    search: str | None = Query(default=None, max_length=200),
    number: str | None = Query(default=None, max_length=50),
    amountFrom: float | None = Query(default=None),
    amountTo: float | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    pageSize: int = Query(default=25, ge=1, le=100),
    client: Client = Depends(get_current_client),
    db: Session = Depends(get_db),
) -> DocumentListResponse:
    allowed_org_ids = _allowed_organization_ids(db, client)
    adapter = OneCAdapter(db)

    try:
        result = adapter.list_documents(
            client_inn=client.inn,
            allowed_org_ids=allowed_org_ids,
            filters=DocumentFilters(
                doc_type=type,
                status=status,
                date_from=dateFrom,
                date_to=dateTo,
                search=search,
                number=number,
                amount_from=amountFrom,
                amount_to=amountTo,
                page=page,
                page_size=pageSize,
            ),
        )
    except OneCIntegrationError as exc:
        logger.warning("Docs list integration error: %s", exc)
        log_event(
            db,
            action="docs.integration_error",
            client_id=client.id,
            inn=client.inn,
            details={"operation": "list"},
        )
        db.commit()
        raise _integration_http_error() from None

    log_event(
        db,
        action="docs.list",
        client_id=client.id,
        inn=client.inn,
        details={"page": page, "pageSize": pageSize, "returned": len(result.items)},
    )
    db.commit()

    return DocumentListResponse(
        items=result.items,
        page=page,
        pageSize=pageSize,
        total=result.total,
        summary={"unpaidTotal": result.unpaid_total, "docsCount": result.total},
    )


@router.get("/{doc_id}", response_model=DocumentDetails)
def get_document(
    doc_id: str,
    type: DocType | None = Query(default=None),
    client: Client = Depends(get_current_client),
    db: Session = Depends(get_db),
) -> DocumentDetails:
    allowed_org_ids = _allowed_organization_ids(db, client)
    adapter = OneCAdapter(db)

    try:
        document = adapter.get_document(
            client_inn=client.inn,
            doc_id=doc_id,
            allowed_org_ids=allowed_org_ids,
            preferred_doc_type=type,
        )
    except OneCIntegrationError as exc:
        logger.warning("Docs details integration error for doc=%s: %s", doc_id, exc)
        log_event(
            db,
            action="docs.integration_error",
            client_id=client.id,
            inn=client.inn,
            document_id=doc_id,
            details={"operation": "details"},
        )
        db.commit()
        raise _integration_http_error() from None

    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    log_event(
        db,
        action="docs.view",
        client_id=client.id,
        inn=client.inn,
        document_id=doc_id,
    )
    db.commit()
    return document


@router.get("/{doc_id}/print")
def print_document(
    doc_id: str,
    form: str,
    type: DocType | None = Query(default=None),
    client: Client = Depends(get_current_client),
    db: Session = Depends(get_db),
) -> Response:
    if form not in ALLOWED_PRINT_FORMS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported print form")

    allowed_org_ids = _allowed_organization_ids(db, client)
    adapter = OneCAdapter(db)

    try:
        payload = adapter.render_pdf(
            client_inn=client.inn,
            doc_id=doc_id,
            allowed_org_ids=allowed_org_ids,
            form=form,
            preferred_doc_type=type,
        )
    except OneCIntegrationError as exc:
        logger.warning("Docs print integration error for doc=%s form=%s: %s", doc_id, form, exc)
        log_event(
            db,
            action="docs.integration_error",
            client_id=client.id,
            inn=client.inn,
            document_id=doc_id,
            details={"operation": "print", "form": form},
        )
        db.commit()
        raise _integration_http_error() from None

    if payload is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    file_bytes, file_name = payload

    log_event(
        db,
        action="docs.download_pdf",
        client_id=client.id,
        inn=client.inn,
        document_id=doc_id,
        details={"form": form},
    )
    db.commit()

    return Response(
        content=file_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": _attachment_content_disposition(file_name)},
    )


@router.get("/{doc_id}/export")
def export_document(
    doc_id: str,
    format: str,
    type: DocType | None = Query(default=None),
    client: Client = Depends(get_current_client),
    db: Session = Depends(get_db),
) -> Response:
    if format not in ALLOWED_EXPORT_FORMATS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported export format")

    allowed_org_ids = _allowed_organization_ids(db, client)
    adapter = OneCAdapter(db)

    try:
        payload = adapter.export_document(
            client_inn=client.inn,
            doc_id=doc_id,
            allowed_org_ids=allowed_org_ids,
            export_format=format,
            preferred_doc_type=type,
        )
    except OneCIntegrationError as exc:
        logger.warning("Docs export integration error for doc=%s format=%s: %s", doc_id, format, exc)
        log_event(
            db,
            action="docs.integration_error",
            client_id=client.id,
            inn=client.inn,
            document_id=doc_id,
            details={"operation": "export", "format": format},
        )
        db.commit()
        raise _integration_http_error() from None

    if payload is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    file_bytes, file_name = payload
    media_type = (
        "text/csv"
        if format == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    log_event(
        db,
        action="docs.export",
        client_id=client.id,
        inn=client.inn,
        document_id=doc_id,
        details={"format": format},
    )
    db.commit()

    return Response(
        content=file_bytes,
        media_type=media_type,
        headers={"Content-Disposition": _attachment_content_disposition(file_name)},
    )

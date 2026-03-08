from __future__ import annotations

import base64
import binascii
import csv
import io
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import quote, urlparse
from uuid import UUID

import httpx
from openpyxl import Workbook
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.models import DocStatus, DocType, Document
from app.schemas import (
    CashDeskBalanceItem,
    DocumentDetails,
    DocumentLineOut,
    DocumentListResponse,
    DocumentSummary,
    NomenclatureBalanceItem,
)
from app.services.serialization import to_document_details, to_document_summary

logger = logging.getLogger(__name__)

_ODATA_METADATA_ROOT_CACHE: dict[str, ET.Element] = {}
_ODATA_METADATA_ENTITY_SETS_CACHE: dict[str, list[str]] = {}
_ODATA_COUNTERPARTY_KEYS_CACHE: dict[tuple[str, str], tuple[float, list[str]]] = {}
_ODATA_COUNTERPARTY_NAME_CACHE: dict[tuple[str, str], tuple[float, str]] = {}
_ODATA_TABLE_OWNER_FIELD_CACHE: dict[tuple[str, str], str] = {}
_ODATA_ITEM_NAME_CACHE: dict[tuple[str, str], str] = {}
_ODATA_CASH_NAME_CACHE: dict[tuple[str, str], tuple[float, str]] = {}
_SHARED_HTTP_CLIENTS: dict[tuple[int, bool], httpx.Client] = {}

_ODATA_CACHE_TTL_SECONDS = 300.0
_MAX_TABLE_ENTITIES_PER_LOOKUP = 6


def _shared_http_client(*, timeout_seconds: int, verify_tls: bool) -> httpx.Client:
    key = (timeout_seconds, verify_tls)
    client = _SHARED_HTTP_CLIENTS.get(key)
    if client is not None:
        return client

    client = httpx.Client(
        timeout=timeout_seconds,
        verify=verify_tls,
        limits=httpx.Limits(
            max_connections=30,
            max_keepalive_connections=10,
            keepalive_expiry=45,
        ),
    )
    _SHARED_HTTP_CLIENTS[key] = client
    return client


class OneCIntegrationError(Exception):
    pass


@dataclass
class DocumentFilters:
    doc_type: DocType | None = None
    status: DocStatus | None = None
    date_from: date | None = None
    date_to: date | None = None
    search: str | None = None
    number: str | None = None
    amount_from: float | None = None
    amount_to: float | None = None
    page: int = 1
    page_size: int = 25


@dataclass
class DocumentListResult:
    items: list[DocumentSummary]
    total: int
    unpaid_total: float


class OneCAdapter:
    def __init__(self, db: Session):
        self.db = db
        self._odata_metadata_root_cache: ET.Element | None = None
        self._odata_metadata_entity_sets_cache: list[str] | None = None

    def list_documents(
        self,
        *,
        client_inn: str,
        allowed_org_ids: list[str],
        filters: DocumentFilters,
    ) -> DocumentListResult:
        mode = settings.onec_integration_mode
        if mode == "local":
            return self._list_documents_local(allowed_org_ids, filters)
        if mode == "odata":
            return self._list_documents_odata(client_inn=client_inn, filters=filters)
        return self._list_documents_remote(client_inn=client_inn, filters=filters)

    def get_document(
        self,
        *,
        client_inn: str,
        doc_id: str,
        allowed_org_ids: list[str],
        preferred_doc_type: DocType | None = None,
    ) -> DocumentDetails | None:
        mode = settings.onec_integration_mode
        if mode == "local":
            return self._get_document_local(doc_id=doc_id, allowed_org_ids=allowed_org_ids)
        if mode == "odata":
            return self._get_document_odata(
                client_inn=client_inn,
                doc_id=doc_id,
                preferred_doc_type=preferred_doc_type,
            )
        return self._get_document_remote(client_inn=client_inn, doc_id=doc_id)

    def render_pdf(
        self,
        *,
        client_inn: str,
        doc_id: str,
        allowed_org_ids: list[str],
        form: str,
        preferred_doc_type: DocType | None = None,
    ) -> tuple[bytes, str] | None:
        mode = settings.onec_integration_mode
        if mode == "local":
            return self._render_pdf_local(doc_id=doc_id, allowed_org_ids=allowed_org_ids, form=form)
        if mode == "odata":
            return self._render_pdf_odata(
                client_inn=client_inn,
                doc_id=doc_id,
                form=form,
                preferred_doc_type=preferred_doc_type,
            )
        return self._render_pdf_remote(
            client_inn=client_inn,
            doc_id=doc_id,
            form=form,
            preferred_doc_type=preferred_doc_type,
        )

    def export_document(
        self,
        *,
        client_inn: str,
        doc_id: str,
        allowed_org_ids: list[str],
        export_format: str,
        preferred_doc_type: DocType | None = None,
    ) -> tuple[bytes, str] | None:
        mode = settings.onec_integration_mode
        if mode == "local":
            return self._export_document_local(
                doc_id=doc_id,
                allowed_org_ids=allowed_org_ids,
                export_format=export_format,
            )
        if mode == "odata":
            return self._export_document_odata(
                client_inn=client_inn,
                doc_id=doc_id,
                export_format=export_format,
                preferred_doc_type=preferred_doc_type,
            )
        return self._export_document_remote(
            client_inn=client_inn,
            doc_id=doc_id,
            export_format=export_format,
        )

    def list_nomenclature_balances(
        self,
        *,
        client_inn: str,
        allowed_org_ids: list[str],
    ) -> list[NomenclatureBalanceItem]:
        mode = settings.onec_integration_mode
        if mode == "odata":
            return self._list_nomenclature_balances_odata()
        if mode == "local":
            return self._list_nomenclature_balances_local(allowed_org_ids=allowed_org_ids)
        return []

    def list_cash_desks(
        self,
        *,
        client_inn: str,
        allowed_org_ids: list[str],
    ) -> list[CashDeskBalanceItem]:
        mode = settings.onec_integration_mode
        if mode == "odata":
            return self._list_cash_desks_odata()
        if mode == "local":
            return self._list_cash_desks_local(allowed_org_ids=allowed_org_ids)
        return []

    def list_cash_desk_documents(
        self,
        *,
        client_inn: str,
        allowed_org_ids: list[str],
        cash_desk_id: str,
        cash_desk_name: str | None = None,
    ) -> list[DocumentSummary]:
        mode = settings.onec_integration_mode
        if mode == "odata":
            return self._list_cash_desk_documents_odata(
                cash_desk_id=cash_desk_id,
                cash_desk_name=cash_desk_name,
            )
        return []

    def _request_remote(
        self,
        *,
        method: str,
        path: str,
        params: dict | None = None,
        base_url: str | None = None,
        accept: str = "application/json",
    ) -> httpx.Response:
        if not base_url:
            base_url = self._base_url()
        if not base_url:
            raise OneCIntegrationError("1C base URL is not configured")

        auth: tuple[str, str] | None = None
        if settings.onec_basic_username and settings.onec_basic_password:
            auth = (settings.onec_basic_username, settings.onec_basic_password)

        headers = {"Accept": accept}
        if settings.onec_service_token:
            headers["Authorization"] = f"Bearer {settings.onec_service_token}"

        timeout_seconds = max(1, int(settings.onec_timeout_seconds))
        try:
            client = _shared_http_client(
                timeout_seconds=timeout_seconds,
                verify_tls=settings.onec_verify_tls,
            )
            response = client.request(
                method,
                f"{base_url.rstrip('/')}{path}",
                params=params,
                headers=headers,
                auth=auth,
                timeout=timeout_seconds,
            )
        except httpx.HTTPError as exc:
            detail = str(exc).strip()
            if detail:
                raise OneCIntegrationError(f"Cannot reach 1C integration endpoint: {detail}") from exc
            raise OneCIntegrationError("Cannot reach 1C integration endpoint") from exc

        return response

    def _base_url(self) -> str | None:
        if settings.onec_integration_mode == "variant_a":
            return settings.onec_api_base_url
        if settings.onec_integration_mode == "variant_b":
            return settings.onec_gateway_base_url or settings.onec_api_base_url
        return None

    def _odata_remote_print_base_urls(self) -> list[str]:
        candidates = [
            settings.onec_gateway_base_url,
            settings.onec_api_base_url,
            *self._derive_remote_base_urls_from_odata(),
        ]
        result: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            normalized = (candidate or "").strip().rstrip("/")
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            result.append(normalized)
        return result

    def _derive_remote_base_urls_from_odata(self) -> list[str]:
        odata_base_url = (settings.onec_odata_base_url or "").strip()
        if not odata_base_url:
            return []

        parsed = urlparse(odata_base_url)
        if not parsed.scheme or not parsed.netloc:
            return []

        path = parsed.path or ""
        marker = "/odata/"
        marker_index = path.lower().find(marker)
        if marker_index <= 0:
            return []

        prefix = path[:marker_index].rstrip("/")
        if not prefix:
            return []

        root = f"{parsed.scheme}://{parsed.netloc}"
        candidates: list[str] = [f"{root}{prefix}/hs/lk/v1"]

        segments = [segment for segment in prefix.strip("/").split("/") if segment]
        if len(segments) >= 2 and len(segments[-1]) == 2:
            without_locale = "/".join(segments[:-1])
            if without_locale:
                candidates.append(f"{root}/{without_locale}/hs/lk/v1")

        return candidates

    def _list_documents_remote(self, *, client_inn: str, filters: DocumentFilters) -> DocumentListResult:
        params: dict[str, str | int | float] = {
            "inn": client_inn,
            "page": filters.page,
            "pageSize": filters.page_size,
        }
        if filters.doc_type:
            params["type"] = filters.doc_type.value
        if filters.status:
            params["status"] = filters.status.value
        if filters.date_from:
            params["dateFrom"] = filters.date_from.isoformat()
        if filters.date_to:
            params["dateTo"] = filters.date_to.isoformat()
        if filters.search:
            params["search"] = filters.search
        if filters.number:
            params["number"] = filters.number
        if filters.amount_from is not None:
            params["amountFrom"] = filters.amount_from
        if filters.amount_to is not None:
            params["amountTo"] = filters.amount_to

        response = self._request_remote(method="GET", path="/docs", params=params)
        if response.status_code != 200:
            raise OneCIntegrationError(f"1C list request failed with status {response.status_code}")

        try:
            payload = response.json()
            list_payload = DocumentListResponse.model_validate(payload)
        except Exception as exc:
            raise OneCIntegrationError("1C returned invalid document list payload") from exc
        return DocumentListResult(
            items=list_payload.items,
            total=list_payload.total,
            unpaid_total=list_payload.summary.unpaid_total,
        )

    def _get_document_remote(self, *, client_inn: str, doc_id: str) -> DocumentDetails | None:
        response = self._request_remote(method="GET", path=f"/docs/{doc_id}", params={"inn": client_inn})
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise OneCIntegrationError(f"1C details request failed with status {response.status_code}")

        try:
            return DocumentDetails.model_validate(response.json())
        except Exception as exc:
            raise OneCIntegrationError("1C returned invalid document details payload") from exc

    def _render_pdf_remote(
        self,
        *,
        client_inn: str,
        doc_id: str,
        form: str,
        preferred_doc_type: DocType | None = None,
        base_url: str | None = None,
    ) -> tuple[bytes, str] | None:
        strategies = self._remote_print_param_candidates(
            client_inn=client_inn,
            form=form,
            preferred_doc_type=preferred_doc_type,
        )
        errors: list[str] = []
        found_404 = False

        for strategy, params in strategies:
            response = self._request_remote(
                method="GET",
                path=f"/docs/{doc_id}/print",
                params=params,
                base_url=base_url,
                accept="application/pdf,application/octet-stream,application/json",
            )
            if response.status_code == 404:
                found_404 = True
                continue
            if response.status_code != 200:
                body_preview = self._response_body_preview(response)
                detail = f"{strategy}:{response.status_code}"
                if body_preview:
                    detail = f"{detail}:{body_preview}"
                errors.append(detail)
                continue
            return response.content, self._extract_filename(response, fallback=f"{doc_id}-{form}.pdf")

        if errors:
            raise OneCIntegrationError(f"1C print request failed ({'; '.join(errors[:3])})")
        if found_404:
            return None
        return None

    def _remote_print_param_candidates(
        self,
        *,
        client_inn: str,
        form: str,
        preferred_doc_type: DocType | None,
    ) -> list[tuple[str, dict[str, str]]]:
        base = {"inn": client_inn, "form": form}
        candidates: list[tuple[str, dict[str, str]]] = []
        if preferred_doc_type is not None:
            candidates.append(
                (
                    "type",
                    {
                        **base,
                        "type": preferred_doc_type.value,
                    },
                )
            )
        candidates.append(("base", base))
        if preferred_doc_type is not None:
            candidates.append(
                (
                    "docType",
                    {
                        **base,
                        "docType": preferred_doc_type.value,
                    },
                )
            )

        deduped: list[tuple[str, dict[str, str]]] = []
        seen: set[tuple[tuple[str, str], ...]] = set()
        for strategy, params in candidates:
            fingerprint = tuple(sorted(params.items()))
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            deduped.append((strategy, params))
        return deduped

    def _response_body_preview(self, response: httpx.Response, max_chars: int = 300) -> str:
        preview = (response.text or "").strip().replace("\n", " ")
        if len(preview) > max_chars:
            return f"{preview[:max_chars]}..."
        return preview

    def _export_document_remote(
        self,
        *,
        client_inn: str,
        doc_id: str,
        export_format: str,
    ) -> tuple[bytes, str] | None:
        response = self._request_remote(
            method="GET",
            path=f"/docs/{doc_id}/export",
            params={"inn": client_inn, "format": export_format},
        )
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise OneCIntegrationError(f"1C export request failed with status {response.status_code}")

        return response.content, self._extract_filename(response, fallback=f"{doc_id}.{export_format}")

    def _extract_filename(self, response: httpx.Response, *, fallback: str) -> str:
        disposition = response.headers.get("content-disposition", "")
        marker = "filename="
        if marker not in disposition:
            return fallback
        raw = disposition.split(marker, maxsplit=1)[1].strip().strip('"')
        return raw or fallback

    def _list_documents_odata(self, *, client_inn: str, filters: DocumentFilters) -> DocumentListResult:
        counterparty_keys = self._odata_counterparty_keys(client_inn)
        if not counterparty_keys:
            return DocumentListResult(items=[], total=0, unpaid_total=0.0)

        summaries: list[DocumentSummary] = []
        entities = self._odata_entities()
        for doc_type, entity in entities.items():
            if filters.doc_type and filters.doc_type != doc_type:
                continue

            rows = self._odata_entity_rows(entity=entity, counterparty_keys=counterparty_keys, filters=filters)
            for row in rows:
                summary = self._odata_to_summary(row=row, doc_type=doc_type)
                if summary is not None:
                    summaries.append(summary)

        summaries = self._apply_post_filters(summaries=summaries, filters=filters)
        summaries.sort(key=lambda item: (item.date, item.number), reverse=True)

        total = len(summaries)
        start = (filters.page - 1) * filters.page_size
        end = start + filters.page_size
        page_items = summaries[start:end]

        unpaid_total = sum(
            item.total_amount
            for item in page_items
            if item.status in {DocStatus.unpaid, DocStatus.partially_paid}
        )
        return DocumentListResult(items=page_items, total=total, unpaid_total=unpaid_total)

    def _get_document_odata(
        self,
        *,
        client_inn: str,
        doc_id: str,
        preferred_doc_type: DocType | None = None,
    ) -> DocumentDetails | None:
        guid = self._normalize_guid(doc_id)
        if guid is None:
            return None

        counterparty_keys = self._odata_counterparty_keys(client_inn)
        if not counterparty_keys:
            return None

        entities = self._odata_entities()
        entity_items = list(entities.items())
        if preferred_doc_type and preferred_doc_type in entities:
            preferred_pair = (preferred_doc_type, entities[preferred_doc_type])
            entity_items = [preferred_pair] + [
                item for item in entity_items if item[0] != preferred_doc_type
            ]

        probe_errors: list[str] = []

        for doc_type, entity in entity_items:
            try:
                row = self._odata_get_by_guid(entity=entity, guid=guid)
            except OneCIntegrationError as exc:
                probe_errors.append(f"{entity}: {exc}")
                continue

            if row is None:
                continue

            row_counterparty_key = self._normalize_guid(
                self._pick(row, settings.onec_odata_document_counterparty_key_field, "Counterparty_Key")
            )
            if row_counterparty_key and row_counterparty_key not in counterparty_keys:
                return None

            try:
                lines = self._odata_lines(entity=entity, guid=guid, row=row)
            except OneCIntegrationError as exc:
                # Some 1C configs expose document header but reject tabular section endpoints.
                # Keep details page available and return header-only payload in this case.
                logger.warning(
                    "OData line lookup error for doc %s in entity %s: %s",
                    guid,
                    entity,
                    exc,
                )
                lines = []
            details = self._odata_to_details(row=row, doc_type=doc_type, lines=lines)
            if details is not None:
                return details

        fallback_details = self._get_document_odata_by_scan(
            client_inn=client_inn,
            guid=guid,
            counterparty_keys=counterparty_keys,
            preferred_doc_type=preferred_doc_type,
        )
        if fallback_details is not None:
            logger.warning(
                "OData details fallback-by-scan used for doc %s (probe_errors=%s)",
                guid,
                "; ".join(probe_errors[:3]) if probe_errors else "none",
            )
            return fallback_details

        if probe_errors and len(probe_errors) == len(entity_items):
            raise OneCIntegrationError("1C OData details lookup failed for all configured entities")

        return None

    def _get_document_odata_by_scan(
        self,
        *,
        client_inn: str,
        guid: str,
        counterparty_keys: list[str],
        preferred_doc_type: DocType | None = None,
    ) -> DocumentDetails | None:
        scan_page_size = min(max(100, settings.onec_odata_top), 500)
        scan_filters = DocumentFilters(
            page=1,
            page_size=scan_page_size,
        )

        entity_items = list(self._odata_entities().items())
        if preferred_doc_type:
            entity_items = [item for item in entity_items if item[0] == preferred_doc_type]

        for doc_type, entity in entity_items:
            try:
                rows = self._odata_entity_rows(
                    entity=entity,
                    counterparty_keys=counterparty_keys,
                    filters=scan_filters,
                )
            except OneCIntegrationError:
                continue

            for row in rows:
                row_guid = self._normalize_guid(self._pick(row, "Ref_Key", "ref_key"))
                if row_guid != guid:
                    continue

                try:
                    lines = self._odata_lines(entity=entity, guid=guid, row=row)
                except OneCIntegrationError:
                    lines = []
                details = self._odata_to_details(row=row, doc_type=doc_type, lines=lines)
                if details is not None:
                    return details

        return None

    def _render_pdf_odata(
        self,
        *,
        client_inn: str,
        doc_id: str,
        form: str,
        preferred_doc_type: DocType | None = None,
    ) -> tuple[bytes, str] | None:
        details = self._get_document_odata(
            client_inn=client_inn,
            doc_id=doc_id,
            preferred_doc_type=preferred_doc_type,
        )
        if details is None:
            return None

        guid = self._normalize_guid(doc_id)
        if guid is None:
            return None

        entity = self._odata_entities().get(details.type)
        if not entity:
            raise OneCIntegrationError("1C OData document entity is not configured for print form")

        odata_print_error: OneCIntegrationError | None = None
        pdf: bytes | None = None

        try:
            pdf = self._fetch_pdf_from_odata_print(
                entity=entity,
                guid=guid,
                form=form,
            )
        except OneCIntegrationError as exc:
            odata_print_error = exc
            logger.warning(
                "OData PDF probe failed for entity=%s guid=%s form=%s: %s",
                entity,
                guid,
                form,
                exc,
            )

        if pdf is not None:
            return pdf, f"{details.number}-{form}.pdf"

        remote_errors: list[str] = []
        for remote_base_url in self._odata_remote_print_base_urls():
            logger.warning(
                "Falling back to remote print endpoint for doc=%s form=%s base=%s",
                doc_id,
                form,
                remote_base_url,
            )
            try:
                remote_payload = self._render_pdf_remote(
                    client_inn=client_inn,
                    doc_id=doc_id,
                    form=form,
                    preferred_doc_type=preferred_doc_type or details.type,
                    base_url=remote_base_url,
                )
            except OneCIntegrationError as exc:
                remote_errors.append(f"{remote_base_url}: {exc}")
                continue
            if remote_payload is not None:
                return remote_payload

        if remote_errors:
            logger.warning(
                "Remote print fallback failed for doc=%s form=%s (errors=%s)",
                doc_id,
                form,
                "; ".join(remote_errors[:3]),
            )
            raise OneCIntegrationError(
                f"1C remote print fallback failed ({'; '.join(remote_errors[:2])})"
            )

        if odata_print_error is not None:
            raise odata_print_error
        raise OneCIntegrationError("1C OData print form is unavailable for this document")

    def _fetch_pdf_from_odata_print(
        self,
        *,
        entity: str,
        guid: str,
        form: str,
    ) -> bytes | None:
        probe_results: list[str] = []
        segment_not_found_count = 0
        attempted = 0
        for path, params in self._odata_pdf_candidates(entity=entity, guid=guid, form=form):
            attempted += 1
            try:
                response = self._request_odata(
                    "GET",
                    path,
                    params=params,
                    timeout_seconds=self._line_request_timeout_seconds(),
                    accept="application/pdf,application/octet-stream,application/json",
                )
            except OneCIntegrationError:
                probe_results.append(f"{path}:request_error")
                continue

            pdf = self._extract_pdf_bytes(response)
            if pdf is not None:
                return pdf
            error_message = self._odata_error_message(response)
            if error_message and "Сегмент пути" in error_message and "не найден" in error_message:
                segment_not_found_count += 1
            detail = f"{path}:{response.status_code}"
            if error_message:
                detail = f"{detail}:{error_message}"
            probe_results.append(detail)

        if attempted and segment_not_found_count == attempted:
            raise OneCIntegrationError(
                "1C OData publication does not expose document print operations (path segment not found)"
            )

        logger.warning(
            "OData ready PDF is unavailable for entity=%s guid=%s form=%s (probes=%s)",
            entity,
            guid,
            form,
            "; ".join(probe_results[:6]) if probe_results else "none",
        )
        return None

    def _odata_pdf_candidates(
        self,
        *,
        entity: str,
        guid: str,
        form: str,
    ) -> list[tuple[str, dict[str, str] | None]]:
        guid_literal = f"guid'{guid}'"
        escaped_form = self._odata_escape(form)
        document_path = f"/{entity}({guid_literal})"

        candidates: list[tuple[str, dict[str, str] | None]] = [
            (f"{document_path}/Print", {"form": form}),
            (f"{document_path}/Print", {"printForm": form}),
            (f"{document_path}/Print", {"name": form}),
            (f"{document_path}/GetPrintForm", {"form": form}),
            (f"{document_path}/GetPrintForm", {"printForm": form}),
            (f"{document_path}/GetPrintForm", {"name": form}),
            (f"{document_path}/Print(Form='{escaped_form}')", None),
            (f"{document_path}/GetPrintForm(Form='{escaped_form}')", None),
        ]

        for function_name in self._odata_print_operation_names(entity=entity):
            candidates.extend(
                [
                    (
                        f"/{function_name}",
                        {
                            "Ref_Key": guid_literal,
                            "Form": form,
                        },
                    ),
                    (
                        f"/{function_name}",
                        {
                            "Ref": guid_literal,
                            "Form": form,
                        },
                    ),
                    (
                        f"/{function_name}",
                        {
                            "Document": guid_literal,
                            "Form": form,
                        },
                    ),
                    (
                        f"/{function_name}",
                        {
                            "Object": guid_literal,
                            "Form": form,
                        },
                    ),
                ]
            )

        deduped: list[tuple[str, dict[str, str] | None]] = []
        seen: set[tuple[str, tuple[tuple[str, str], ...]]] = set()
        for path, params in candidates:
            normalized_params = tuple(sorted((params or {}).items()))
            key = (path, normalized_params)
            if key in seen:
                continue
            seen.add(key)
            deduped.append((path, params))
        return deduped[:20]

    def _odata_print_operation_names(self, *, entity: str) -> list[str]:
        root = self._odata_metadata_root()
        if root is None:
            return []

        markers = ("print", "pdf", "печат", "форма")
        entity_lower = entity.lower()
        names: list[str] = []
        seen: set[str] = set()

        for tag in ("FunctionImport", "ActionImport"):
            for node in root.findall(f".//{{*}}{tag}"):
                name = node.attrib.get("Name")
                if not name or name in seen:
                    continue

                name_lower = name.lower()
                if not any(marker in name_lower for marker in markers):
                    continue
                if entity_lower not in name_lower and "document" not in name_lower and "документ" not in name_lower:
                    continue

                seen.add(name)
                names.append(name)

        return names

    def _extract_pdf_bytes(self, response: httpx.Response) -> bytes | None:
        if response.status_code != 200:
            return None
        if not response.content:
            return None

        content = response.content
        if content.startswith(b"%PDF-"):
            return content

        content_type = response.headers.get("content-type", "").lower()
        if "application/pdf" in content_type:
            return content

        if "json" not in content_type and not content.startswith((b"{", b"[", b'"')):
            return None

        try:
            payload = response.json()
        except Exception:
            return None

        return self._extract_pdf_bytes_from_payload(payload)

    def _extract_pdf_bytes_from_payload(self, payload: Any) -> bytes | None:
        if isinstance(payload, str):
            return self._decode_pdf_base64(payload)

        if isinstance(payload, list):
            for item in payload:
                extracted = self._extract_pdf_bytes_from_payload(item)
                if extracted is not None:
                    return extracted
            return None

        if not isinstance(payload, dict):
            return None

        priority_keys = (
            "pdf",
            "PDF",
            "file",
            "File",
            "data",
            "Data",
            "value",
            "Value",
            "result",
            "Result",
            "content",
            "Content",
            "binary",
            "Binary",
        )

        for key in priority_keys:
            if key not in payload:
                continue
            extracted = self._extract_pdf_bytes_from_payload(payload[key])
            if extracted is not None:
                return extracted

        for value in payload.values():
            extracted = self._extract_pdf_bytes_from_payload(value)
            if extracted is not None:
                return extracted

        return None

    def _decode_pdf_base64(self, value: str) -> bytes | None:
        raw = value.strip()
        if not raw:
            return None
        if raw.startswith("%PDF-"):
            return raw.encode("latin-1", errors="ignore")
        if raw.startswith("data:application/pdf;base64,"):
            raw = raw.split(",", maxsplit=1)[1]
        if len(raw) < 8:
            return None

        try:
            decoded = base64.b64decode(raw, validate=True)
        except binascii.Error:
            return None

        if decoded.startswith(b"%PDF-"):
            return decoded
        return None

    def _odata_error_message(self, response: httpx.Response) -> str | None:
        try:
            payload = response.json()
        except Exception:
            return None

        if not isinstance(payload, dict):
            return None

        error_payload = payload.get("odata.error")
        if not isinstance(error_payload, dict):
            error_payload = payload.get("error")
        if not isinstance(error_payload, dict):
            return None

        message_payload = error_payload.get("message")
        if isinstance(message_payload, dict):
            value = message_payload.get("value")
            if isinstance(value, str):
                return value
        if isinstance(message_payload, str):
            return message_payload

        return None

    def _export_document_odata(
        self,
        *,
        client_inn: str,
        doc_id: str,
        export_format: str,
        preferred_doc_type: DocType | None = None,
    ) -> tuple[bytes, str] | None:
        details = self._get_document_odata(
            client_inn=client_inn,
            doc_id=doc_id,
            preferred_doc_type=preferred_doc_type,
        )
        if details is None:
            return None

        if export_format == "csv":
            payload = self._export_csv_from_details(details)
        else:
            payload = self._export_xlsx_from_details(details)

        return payload, f"{details.number}.{export_format}"

    def _list_nomenclature_balances_local(
        self,
        *,
        allowed_org_ids: list[str],
    ) -> list[NomenclatureBalanceItem]:
        return []

    def _list_cash_desks_local(
        self,
        *,
        allowed_org_ids: list[str],
    ) -> list[CashDeskBalanceItem]:
        return []

    def _list_nomenclature_balances_odata(self) -> list[NomenclatureBalanceItem]:
        catalog_items: dict[str, dict[str, Any]] = {}
        names_index: dict[str, str] = {}
        matched_stock_name_keys: set[str] = set()

        catalog_entities = self._odata_nomenclature_entities()
        for entity in catalog_entities:
            rows = self._odata_read_entity_rows(
                entity=entity,
                top=min(max(120, settings.onec_odata_top), 500),
                select_fields=[
                    "Ref_Key",
                    "Description",
                    "Наименование",
                    "Name",
                    "Артикул",
                    "Article",
                    "ЕдиницаХраненияОстатков",
                    "UnitOfMeasure",
                    "ЕдиницаИзмерения",
                    "Остаток",
                    "QuantityOnHand",
                ],
            )
            if not rows:
                continue

            for row in rows:
                name = self._as_text(
                    self._pick(
                        row,
                        "Description",
                        "description",
                        "Наименование",
                        "Name",
                        "presentation",
                        "Presentation",
                    )
                )
                if not name:
                    continue

                guid = self._normalize_guid(self._pick(row, "Ref_Key", "ref_key"))
                entry_id = guid or self._synthetic_entity_id(prefix="nomenclature", name=name)

                unit_ref = self._pick(
                    row,
                    "ЕдиницаХраненияОстатков",
                    "ЕдиницаИзмерения",
                    "ЕдИзм",
                    "UnitOfMeasure",
                    "UOM",
                )
                unit = (
                    self._as_entity_name(unit_ref)
                    or self._resolve_deferred_entity_name(unit_ref)
                    or self._as_text(unit_ref)
                )
                if unit and self._looks_like_guid_text(unit):
                    unit = None

                stock_balance = self._to_float(
                    self._pick(
                        row,
                        "Остаток",
                        "ОстатокТовара",
                        "СвободныйОстаток",
                        "QuantityOnHand",
                        "Stock",
                        "Balance",
                    )
                )

                catalog_items[entry_id] = {
                    "id": entry_id,
                    "name": name,
                    "article": self._as_text(self._pick(row, "Артикул", "Article", "Код", "Code")),
                    "unit": unit,
                    "stock_balance": stock_balance,
                    "guid": guid,
                }
                names_index[name.strip().lower()] = entry_id

            if catalog_items:
                break

        stock_guid_totals, stock_name_totals = self._odata_nomenclature_stock_totals()
        for item in catalog_items.values():
            guid = item.get("guid")
            if guid and guid in stock_guid_totals:
                item["stock_balance"] = stock_guid_totals[guid]
                continue

            name_key = str(item["name"]).strip().lower()
            if name_key in stock_name_totals:
                item["stock_balance"] = stock_name_totals[name_key]
                matched_stock_name_keys.add(name_key)

        for guid, stock_balance in stock_guid_totals.items():
            if guid in catalog_items:
                continue
            catalog_items[guid] = {
                "id": guid,
                "name": guid,
                "article": None,
                "unit": None,
                "stock_balance": stock_balance,
                "guid": guid,
            }

        for name_key, stock_balance in stock_name_totals.items():
            if name_key in matched_stock_name_keys:
                continue
            if name_key in names_index:
                continue

            name = self._restore_name_from_key(name_key)
            synthetic_id = self._synthetic_entity_id(prefix="nomenclature", name=name)
            if synthetic_id in catalog_items:
                continue
            catalog_items[synthetic_id] = {
                "id": synthetic_id,
                "name": name,
                "article": None,
                "unit": None,
                "stock_balance": stock_balance,
                "guid": None,
            }

        result = [
            NomenclatureBalanceItem(
                id=str(item["id"]),
                name=str(item["name"]),
                article=item.get("article"),
                unit=item.get("unit"),
                stockBalance=float(item.get("stock_balance", 0.0)),
            )
            for item in catalog_items.values()
        ]
        result.sort(key=lambda item: item.name.lower())
        return result

    def _list_cash_desks_odata(self) -> list[CashDeskBalanceItem]:
        cash_items: dict[str, dict[str, Any]] = {}
        names_index: dict[str, str] = {}
        matched_balance_name_keys: set[str] = set()

        for entity in self._odata_cash_desk_entities():
            rows = self._odata_read_entity_rows(
                entity=entity,
                top=min(max(80, settings.onec_odata_top), 300),
                select_fields=[
                    "Ref_Key",
                    "Description",
                    "Наименование",
                    "Name",
                    "Валюта",
                    "Currency",
                ],
            )
            if not rows:
                continue

            for row in rows:
                name = self._as_text(
                    self._pick(
                        row,
                        "Description",
                        "description",
                        "Наименование",
                        "Name",
                        "presentation",
                        "Presentation",
                    )
                )
                if not name:
                    continue

                guid = self._normalize_guid(self._pick(row, "Ref_Key", "ref_key"))
                entry_id = guid or self._synthetic_entity_id(prefix="cash", name=name)
                currency = self._currency_code(self._pick(row, "Валюта", "Currency", "CurrencyCode"))

                cash_items[entry_id] = {
                    "id": entry_id,
                    "name": name,
                    "currency": currency,
                    "balance": self._to_float(self._pick(row, "Остаток", "Balance", "СуммаОстаток")),
                    "guid": guid,
                }
                names_index[name.strip().lower()] = entry_id

        cash_guid_totals, cash_name_totals = self._odata_cash_balance_totals()
        for item in cash_items.values():
            guid = item.get("guid")
            if guid and self._looks_like_guid_text(str(item.get("name", ""))):
                resolved_name = self._resolve_cash_name_by_guid(guid)
                if resolved_name:
                    item["name"] = resolved_name
                    names_index[resolved_name.strip().lower()] = str(item["id"])
            if guid and guid in cash_guid_totals:
                item["balance"] = cash_guid_totals[guid]
                continue

            name_key = str(item["name"]).strip().lower()
            if name_key in cash_name_totals:
                item["balance"] = cash_name_totals[name_key]
                matched_balance_name_keys.add(name_key)

        for guid, balance in cash_guid_totals.items():
            if guid in cash_items:
                continue
            resolved_name = self._resolve_cash_name_by_guid(guid)
            if resolved_name:
                name_key = resolved_name.strip().lower()
                existing_id = names_index.get(name_key)
                if existing_id and existing_id in cash_items:
                    existing_item = cash_items[existing_id]
                    existing_item["balance"] = balance
                    if not existing_item.get("guid"):
                        existing_item["guid"] = guid
                    continue
            cash_items[guid] = {
                "id": guid,
                "name": resolved_name or guid,
                "currency": "RUB",
                "balance": balance,
                "guid": guid,
            }

        for name_key, balance in cash_name_totals.items():
            if name_key in matched_balance_name_keys:
                continue
            if name_key in names_index:
                continue
            name = self._restore_name_from_key(name_key)
            synthetic_id = self._synthetic_entity_id(prefix="cash", name=name)
            if synthetic_id in cash_items:
                continue
            cash_items[synthetic_id] = {
                "id": synthetic_id,
                "name": name,
                "currency": "RUB",
                "balance": balance,
                "guid": None,
            }

        result = [
            CashDeskBalanceItem(
                id=str(item["id"]),
                name=str(item["name"]),
                currency=self._currency_code(item.get("currency")),
                balance=float(item.get("balance", 0.0)),
            )
            for item in cash_items.values()
        ]
        result.sort(key=lambda item: item.name.lower())
        return result

    def _list_cash_desk_documents_odata(
        self,
        *,
        cash_desk_id: str,
        cash_desk_name: str | None = None,
    ) -> list[DocumentSummary]:
        cash_guid = self._normalize_guid(cash_desk_id)
        cash_name_key = (cash_desk_name or "").strip().lower() or None
        if not cash_guid and not cash_name_key:
            return []

        summaries: list[DocumentSummary] = []
        seen_ids: set[str] = set()
        max_rows_per_entity = min(max(120, settings.onec_odata_top), 500)

        for entity in self._odata_cash_document_entities():
            rows = self._odata_entity_rows_without_filters(
                entity=entity,
                max_rows=max_rows_per_entity,
            )
            if not rows:
                continue

            doc_type = self._cash_document_type_from_entity(entity)
            for row in rows:
                if not self._row_matches_cash_desk(
                    row=row,
                    cash_guid=cash_guid,
                    cash_name_key=cash_name_key,
                ):
                    continue

                summary = self._odata_to_summary(row=row, doc_type=doc_type)
                if summary is None:
                    continue
                if summary.id in seen_ids:
                    continue

                seen_ids.add(summary.id)
                summaries.append(summary)

        summaries.sort(
            key=lambda item: (
                item.date,
                item.last_changed_at,
                item.number,
            ),
            reverse=True,
        )
        return summaries

    def _odata_cash_document_entities(self) -> list[str]:
        metadata_candidates: list[str] = []
        markers = (
            "касс",
            "cash",
            "чек",
            "receipt",
            "пко",
            "рко",
            "kkm",
            "kkt",
            "эквайр",
            "acquiring",
            "оплат",
            "payment",
            "денеж",
            "money",
        )

        for entity_name in self._odata_entity_set_names_from_metadata():
            entity_name_l = entity_name.lower()
            if not entity_name_l.startswith("document_"):
                continue
            if any(marker in entity_name_l for marker in markers):
                metadata_candidates.append(entity_name)

        configured_entities = [
            entity
            for entity in (
                settings.onec_odata_entity_payment,
                settings.onec_odata_entity_receipt,
                settings.onec_odata_entity_expense,
            )
            if entity
        ]
        fallback_entities = [
            "Document_ПриходныйКассовыйОрдер",
            "Document_РасходныйКассовыйОрдер",
            "Document_ПоступлениеНаличныхДенежныхСредств",
            "Document_ВыдачаНаличныхДенежныхСредств",
            "Document_КассовыйЧек",
            "Document_ЧекККМ",
            "Document_CashReceipt",
            "Document_CashExpense",
            "Document_CashOrder",
        ]

        deduped: list[str] = []
        seen: set[str] = set()
        for candidate in [*configured_entities, *metadata_candidates, *fallback_entities]:
            if candidate in seen:
                continue
            seen.add(candidate)
            deduped.append(candidate)
        return deduped

    def _cash_document_type_from_entity(self, entity: str) -> DocType:
        for doc_type, configured_entity in self._odata_entities().items():
            if configured_entity == entity:
                return doc_type

        entity_l = entity.lower()
        if any(marker in entity_l for marker in ("заказ", "order", "счет", "invoice")):
            return DocType.invoice
        if any(marker in entity_l for marker in ("приход", "receipt")):
            return DocType.receipt
        if any(marker in entity_l for marker in ("расход", "expense")):
            return DocType.expense
        return DocType.payment

    def _odata_entity_rows_without_filters(
        self,
        *,
        entity: str,
        max_rows: int,
    ) -> list[dict[str, Any]]:
        top = min(max(50, settings.onec_odata_top), 200)
        rows: list[dict[str, Any]] = []
        skip = 0

        while len(rows) < max_rows:
            chunk_size = min(top, max_rows - len(rows))
            response = self._request_odata(
                "GET",
                f"/{entity}",
                params={
                    "$format": "json",
                    "$top": chunk_size,
                    "$skip": skip,
                },
            )
            if response.status_code in {400, 404}:
                return rows
            if response.status_code != 200:
                logger.warning(
                    "OData unfiltered read failed for entity %s status=%s",
                    entity,
                    response.status_code,
                )
                return rows

            payload = response.json()
            chunk_rows = self._odata_items(payload)
            if not chunk_rows:
                chunk_rows = self._extract_nested_odata_items(payload)
            if not chunk_rows:
                break

            rows.extend(chunk_rows)
            if len(chunk_rows) < chunk_size:
                break

            skip += chunk_size

        return rows[:max_rows]

    def _row_matches_cash_desk(
        self,
        *,
        row: dict[str, Any],
        cash_guid: str | None,
        cash_name_key: str | None,
    ) -> bool:
        row_cash_guid = self._extract_cash_reference_guid(row)
        if cash_guid and row_cash_guid and row_cash_guid == cash_guid:
            return True

        row_cash_name = self._extract_cash_reference_name(row)
        if cash_name_key and row_cash_name:
            row_name_key = row_cash_name.strip().lower()
            if (
                row_name_key == cash_name_key
                or row_name_key in cash_name_key
                or cash_name_key in row_name_key
            ):
                return True

        return False

    def _is_cash_related_key(self, key: str) -> bool:
        key_l = key.lower()
        return "касс" in key_l or "cash" in key_l

    def _extract_cash_reference_guid(self, row: dict[str, Any]) -> str | None:
        explicit_keys = (
            "Касса_Key",
            "КассаККМ_Key",
            "КассаПредприятия_Key",
            "КассаОрганизации_Key",
            "КассаСсылка_Key",
            "CashDesk_Key",
            "Cashbox_Key",
            "CashRegister_Key",
        )
        for key in explicit_keys:
            value = row.get(key)
            if value is None:
                continue
            if self._reference_value_is_non_cash(value):
                continue
            if key.endswith("_Key"):
                ref_value = row.get(key[:-4])
                if self._reference_value_is_non_cash(ref_value):
                    continue

            guid = self._normalize_guid(value)
            if guid:
                return guid

        for key, value in row.items():
            if not self._is_cash_related_key(key):
                continue
            if self._reference_value_is_non_cash(value):
                continue
            if key.endswith("_Key"):
                ref_value = row.get(key[:-4])
                if self._reference_value_is_non_cash(ref_value):
                    continue
            guid = self._normalize_guid(value)
            if guid:
                return guid
        return None

    def _extract_cash_reference_name(self, row: dict[str, Any]) -> str | None:
        explicit_keys = (
            "КассаНаименование",
            "КассаККМ_Description",
            "КассаПредприятия_Description",
            "КассаОрганизации_Description",
            "CashDeskName",
            "CashDesk_Description",
            "CashRegister_Description",
            "Касса",
            "КассаККМ",
            "КассаПредприятия",
            "КассаОрганизации",
            "CashDesk",
            "Cashbox",
            "CashRegister",
        )
        for key in explicit_keys:
            value = row.get(key)
            if value is None:
                continue
            if self._reference_value_is_non_cash(value):
                continue
            name = self._clean_cash_reference_name(
                self._as_entity_name(value)
                or self._resolve_deferred_entity_name(value)
                or self._as_text(value)
            )
            if name:
                return name

        for key, value in row.items():
            if not self._is_cash_related_key(key):
                continue
            if self._reference_value_is_non_cash(value):
                continue

            name = self._clean_cash_reference_name(self._as_entity_name(value))
            if name:
                return name

            resolved_name = self._clean_cash_reference_name(self._resolve_deferred_entity_name(value))
            if resolved_name:
                return resolved_name

            key_l = key.lower()
            if any(marker in key_l for marker in ("name", "наимен", "description", "presentation")):
                text = self._clean_cash_reference_name(self._as_text(value))
                if text:
                    return text

        return None

    def _clean_cash_reference_name(self, value: str | None) -> str | None:
        text = (value or "").strip()
        if not text:
            return None
        if self._looks_like_guid_text(text):
            return None
        if self._looks_like_technical_odata_name(text):
            return None
        return text

    def _looks_like_technical_odata_name(self, text: str) -> bool:
        normalized = text.strip()
        if not normalized:
            return False
        if normalized.lower().startswith("standardodata."):
            return True
        return bool(
            re.fullmatch(
                r"(?i)(catalog_|document_|accumulationregister_|informationregister_|accountingregister_)[a-zа-я0-9_]+",
                normalized,
            )
        )

    def _reference_value_is_non_cash(self, value: Any) -> bool:
        entity_hint = self._reference_entity_hint(value)
        if not entity_hint:
            return False
        hint_l = entity_hint.lower()
        bank_markers = (
            "банковск",
            "bankaccount",
            "bank_account",
            "bankaccounts",
            "bank_accounts",
            "расчетнсчет",
            "счетаорганизаций",
            "settlementaccount",
        )
        return any(marker in hint_l for marker in bank_markers)

    def _reference_entity_hint(self, value: Any) -> str | None:
        if value is None:
            return None

        if isinstance(value, dict):
            metadata = value.get("__metadata")
            if isinstance(metadata, dict):
                type_value = metadata.get("type")
                if isinstance(type_value, str) and type_value.strip():
                    return type_value.strip()

            deferred = value.get("__deferred")
            if isinstance(deferred, dict):
                uri = deferred.get("uri")
                if isinstance(uri, str):
                    parsed = self._entity_hint_from_uri(uri)
                    if parsed:
                        return parsed

            for key in ("type", "Type", "EntityType", "entityType", "EntitySet", "entitySet"):
                raw_value = value.get(key)
                if isinstance(raw_value, str) and raw_value.strip():
                    return raw_value.strip()

        text = self._as_text(value)
        if not text:
            return None

        if text.lower().startswith("standardodata."):
            return text

        parsed = self._entity_hint_from_uri(text)
        if parsed:
            return parsed

        if re.search(
            r"(?i)(catalog_|document_|accumulationregister_|informationregister_|accountingregister_)",
            text,
        ):
            return text
        return None

    def _entity_hint_from_uri(self, uri: str) -> str | None:
        normalized = uri.strip()
        if not normalized:
            return None

        if normalized.startswith("http://") or normalized.startswith("https://"):
            path = urlparse(normalized).path
            if path:
                normalized = path

        normalized = normalized.strip("/")
        if not normalized:
            return None

        candidate = normalized.split("/")[-1]
        if "(" in candidate:
            candidate = candidate.split("(", maxsplit=1)[0]
        if not candidate:
            return None
        return candidate

    def _resolve_cash_name_by_guid(self, guid: str) -> str | None:
        normalized_guid = self._normalize_guid(guid)
        if not normalized_guid:
            return None

        cache_key = (self._odata_metadata_cache_key(), normalized_guid)
        now = time.monotonic()
        cached = _ODATA_CASH_NAME_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return cached[1]

        for entity in self._odata_cash_desk_entities():
            response = self._request_odata(
                "GET",
                f"/{entity}",
                params={
                    "$format": "json",
                    "$top": 1,
                    "$filter": f"Ref_Key eq guid'{normalized_guid}'",
                    "$select": "Description,Наименование,Name,presentation,Presentation",
                },
                timeout_seconds=self._line_request_timeout_seconds(),
            )
            if response.status_code == 400:
                response = self._request_odata(
                    "GET",
                    f"/{entity}",
                    params={
                        "$format": "json",
                        "$top": 1,
                        "$filter": f"Ref_Key eq guid'{normalized_guid}'",
                    },
                    timeout_seconds=self._line_request_timeout_seconds(),
                )

            if response.status_code in {400, 404}:
                continue
            if response.status_code != 200:
                continue

            row = self._odata_single(response.json())
            if not row:
                continue

            name = self._clean_cash_reference_name(self._as_text(
                self._pick(
                    row,
                    "Description",
                    "description",
                    "Наименование",
                    "Name",
                    "presentation",
                    "Presentation",
                )
            ))
            if not name:
                continue

            _ODATA_CASH_NAME_CACHE[cache_key] = (
                now + _ODATA_CACHE_TTL_SECONDS,
                name,
            )
            return name

        # Some configurations keep cash names only in balance registers.
        for entity in self._odata_cash_balance_entities():
            rows = self._odata_read_entity_rows(
                entity=entity,
                top=min(max(80, settings.onec_odata_top // 2), 220),
            )
            for row in rows:
                row_guid = self._extract_cash_reference_guid(row)
                if row_guid != normalized_guid:
                    continue

                name = self._clean_cash_reference_name(self._as_text(
                    self._pick(
                        row,
                        "КассаНаименование",
                        "КассаККМ_Description",
                        "КассаПредприятия_Description",
                        "КассаОрганизации_Description",
                        "CashDeskName",
                        "CashDesk_Description",
                        "CashRegister_Description",
                    )
                )) or self._extract_cash_reference_name(row)
                if not name:
                    continue

                _ODATA_CASH_NAME_CACHE[cache_key] = (
                    now + _ODATA_CACHE_TTL_SECONDS,
                    name,
                )
                return name

        return None

    def _odata_nomenclature_stock_totals(self) -> tuple[dict[str, float], dict[str, float]]:
        by_guid: dict[str, float] = {}
        by_name: dict[str, float] = {}

        for entity in self._odata_nomenclature_balance_entities():
            rows = self._odata_read_entity_rows(
                entity=entity,
                top=min(max(200, settings.onec_odata_top), 800),
            )
            for row in rows:
                balance = self._extract_quantity_balance_from_row(row)
                item_ref = self._pick(
                    row,
                    "Номенклатура",
                    "Товар",
                    "Item",
                    "Product",
                    "НоменклатураСсылка",
                )
                item_guid = self._normalize_guid(
                    self._pick(
                        row,
                        "Номенклатура_Key",
                        "Товар_Key",
                        "Item_Key",
                        "Product_Key",
                        "НоменклатураСсылка_Key",
                        "ItemRef_Key",
                    )
                ) or self._normalize_guid(item_ref)

                if item_guid:
                    by_guid[item_guid] = by_guid.get(item_guid, 0.0) + balance
                    continue

                item_name = (
                    self._as_entity_name(item_ref)
                    or self._resolve_deferred_entity_name(item_ref)
                    or self._as_text(
                        self._pick(
                            row,
                            "НоменклатураНаименование",
                            "ItemName",
                            "Наименование",
                            "Description",
                            "Name",
                        )
                    )
                )
                if not item_name:
                    continue
                key = item_name.strip().lower()
                by_name[key] = by_name.get(key, 0.0) + balance

        return by_guid, by_name

    def _odata_cash_balance_totals(self) -> tuple[dict[str, float], dict[str, float]]:
        primary_entities = self._odata_cash_balance_entities()
        primary_guid, primary_name = self._best_cash_totals_from_entities(
            entities=primary_entities,
            top=min(max(120, settings.onec_odata_top), 500),
        )
        if not self._cash_totals_are_empty(by_guid=primary_guid, by_name=primary_name):
            return primary_guid, primary_name

        fallback_entities = self._odata_additional_cash_balance_entities(
            exclude=set(primary_entities),
        )
        fallback_guid, fallback_name = self._best_cash_totals_from_entities(
            entities=fallback_entities,
            top=min(max(80, settings.onec_odata_top // 2), 250),
        )
        return fallback_guid, fallback_name

    def _best_cash_totals_from_entities(
        self,
        *,
        entities: list[str],
        top: int,
    ) -> tuple[dict[str, float], dict[str, float]]:
        best_guid: dict[str, float] = {}
        best_name: dict[str, float] = {}
        best_score = -1
        best_entity: str | None = None
        best_stats: dict[str, int] = {}

        for entity in entities:
            rows = self._odata_read_entity_rows(
                entity=entity,
                top=top,
            )
            entity_guid, entity_name, stats = self._cash_totals_from_rows(rows)
            if not entity_guid and not entity_name:
                continue

            score = self._cash_totals_score(
                by_guid=entity_guid,
                by_name=entity_name,
                stats=stats,
            )
            if score <= best_score:
                continue

            best_score = score
            best_guid = entity_guid
            best_name = entity_name
            best_entity = entity
            best_stats = stats

        if best_entity:
            logger.info(
                "OData cash balance source selected: entity=%s explicitRows=%s movementRows=%s nonZero=%s cashCount=%s",
                best_entity,
                best_stats.get("explicit_rows", 0),
                best_stats.get("movement_rows", 0),
                best_stats.get("non_zero", 0),
                best_stats.get("cash_count", 0),
            )

        return best_guid, best_name

    def _cash_totals_from_rows(
        self,
        rows: list[dict[str, Any]],
    ) -> tuple[dict[str, float], dict[str, float], dict[str, int]]:
        by_guid: dict[str, float] = {}
        by_name: dict[str, float] = {}
        latest_guid_period: dict[str, datetime] = {}
        latest_name_period: dict[str, datetime] = {}

        explicit_rows = 0
        movement_rows = 0
        period_rows = 0

        for row in rows:
            cash_guid = self._extract_cash_reference_guid(row)
            cash_name = self._extract_cash_reference_name(row)
            if not cash_guid and not cash_name:
                continue

            explicit_balance = self._extract_explicit_cash_balance(row)
            period = self._extract_row_datetime(row)
            if period is not None:
                period_rows += 1

            if explicit_balance is not None:
                explicit_rows += 1
                if cash_guid:
                    self._accumulate_cash_value_for_period(
                        totals=by_guid,
                        latest_periods=latest_guid_period,
                        key=cash_guid,
                        value=explicit_balance,
                        period=period,
                    )
                else:
                    key = cash_name.strip().lower()
                    self._accumulate_cash_value_for_period(
                        totals=by_name,
                        latest_periods=latest_name_period,
                        key=key,
                        value=explicit_balance,
                        period=period,
                    )
                continue

            movement_delta = self._extract_cash_movement_delta(row)
            if movement_delta is None:
                continue

            movement_rows += 1
            if cash_guid:
                by_guid[cash_guid] = by_guid.get(cash_guid, 0.0) + movement_delta
            else:
                key = cash_name.strip().lower()
                by_name[key] = by_name.get(key, 0.0) + movement_delta

        non_zero = sum(
            1 for value in [*by_guid.values(), *by_name.values()]
            if abs(value) > 1e-9
        )
        stats = {
            "explicit_rows": explicit_rows,
            "movement_rows": movement_rows,
            "period_rows": period_rows,
            "non_zero": non_zero,
            "cash_count": len(by_guid) + len(by_name),
        }
        return by_guid, by_name, stats

    def _cash_totals_score(
        self,
        *,
        by_guid: dict[str, float],
        by_name: dict[str, float],
        stats: dict[str, int],
    ) -> int:
        if not by_guid and not by_name:
            return -1

        explicit_rows = stats.get("explicit_rows", 0)
        movement_rows = stats.get("movement_rows", 0)
        non_zero = stats.get("non_zero", 0)
        cash_count = stats.get("cash_count", 0)
        period_rows = stats.get("period_rows", 0)

        score = 0
        if explicit_rows > 0:
            score += 100_000
        score += non_zero * 1_000
        score += cash_count * 100
        score += explicit_rows * 3 + movement_rows
        if period_rows > 0:
            score += 50
        return score

    def _accumulate_cash_value_for_period(
        self,
        *,
        totals: dict[str, float],
        latest_periods: dict[str, datetime],
        key: str,
        value: float,
        period: datetime | None,
    ) -> None:
        if period is None:
            totals[key] = totals.get(key, 0.0) + value
            return

        latest_period = latest_periods.get(key)
        if latest_period is None or period > latest_period:
            latest_periods[key] = period
            totals[key] = value
            return
        if period == latest_period:
            totals[key] = totals.get(key, 0.0) + value

    def _cash_totals_are_empty(self, *, by_guid: dict[str, float], by_name: dict[str, float]) -> bool:
        if by_guid or by_name:
            values = [*by_guid.values(), *by_name.values()]
            return not any(abs(value) > 1e-9 for value in values)
        return True

    def _odata_additional_cash_balance_entities(self, *, exclude: set[str]) -> list[str]:
        preferred: list[str] = []
        others: list[str] = []

        for entity_name in self._odata_entity_set_names_from_metadata():
            if entity_name in exclude:
                continue

            entity_name_l = entity_name.lower()
            if not (
                entity_name_l.startswith("accumulationregister_")
                or entity_name_l.startswith("informationregister_")
                or entity_name_l.startswith("accountingregister_")
            ):
                continue

            if any(
                marker in entity_name_l
                for marker in (
                    "остат",
                    "balance",
                    "денеж",
                    "money",
                    "касс",
                    "cash",
                    "фин",
                )
            ):
                preferred.append(entity_name)
            else:
                others.append(entity_name)

        return [*preferred, *others][:35]

    def _extract_quantity_balance_from_row(self, row: dict[str, Any]) -> float:
        explicit = self._numeric_from_value(
            self._pick(
                row,
                "КоличествоОстаток",
                "ОстатокКоличество",
                "ОстатокКоличествоКонечный",
                "КоличествоКонечныйОстаток",
                "СвободныйОстаток",
                "Balance",
                "QuantityBalance",
                "Quantity",
                "Количество",
                "Остаток",
            )
        )

        strong: list[float] = []
        weak: list[float] = []
        for key, value in row.items():
            numeric = self._numeric_from_value(value)
            if numeric is None:
                continue
            key_l = key.lower()
            if self._non_balance_field_key(key_l):
                continue

            has_balance_marker = "остат" in key_l or "balance" in key_l
            has_quantity_marker = "колич" in key_l or "quantity" in key_l or "qty" in key_l
            if has_balance_marker and has_quantity_marker:
                strong.append(numeric)
            elif has_balance_marker:
                weak.append(numeric)

        if strong:
            return max(strong, key=abs)
        if explicit is not None:
            return explicit
        if weak:
            return max(weak, key=abs)
        return 0.0

    def _extract_cash_balance_from_row(self, row: dict[str, Any]) -> float:
        explicit_balance = self._extract_explicit_cash_balance(row)
        if explicit_balance is not None:
            return explicit_balance

        opening_balance = self._numeric_from_value(
            self._pick(
                row,
                "СуммаНачальныйОстаток",
                "НачальныйОстатокСумма",
                "СуммаОстатокНачальный",
                "AmountOpeningBalance",
                "OpeningBalanceAmount",
            )
        )
        turnover_income = self._numeric_from_value(
            self._pick(
                row,
                "Приход",
                "СуммаПриход",
                "СуммаПрихода",
                "Income",
                "InAmount",
                "Debit",
                "DebitAmount",
            )
        )
        turnover_expense = self._numeric_from_value(
            self._pick(
                row,
                "Расход",
                "СуммаРасход",
                "СуммаРасхода",
                "Expense",
                "OutAmount",
                "Credit",
                "CreditAmount",
            )
        )
        if opening_balance is not None and (turnover_income is not None or turnover_expense is not None):
            return opening_balance + (turnover_income or 0.0) - (turnover_expense or 0.0)

        movement_delta = self._extract_cash_movement_delta(row)
        if movement_delta is not None:
            return movement_delta

        strong: list[float] = []
        weak: list[float] = []
        for key, value in row.items():
            numeric = self._numeric_from_value(value)
            if numeric is None:
                continue
            key_l = key.lower()
            if self._non_balance_field_key(key_l):
                continue

            has_balance_marker = "остат" in key_l or "balance" in key_l
            has_money_marker = (
                "сумм" in key_l
                or "amount" in key_l
                or "денеж" in key_l
                or "money" in key_l
                or "cash" in key_l
            )

            if has_balance_marker and has_money_marker:
                strong.append(numeric)
            elif has_balance_marker or has_money_marker:
                weak.append(numeric)

        if strong:
            return max(strong, key=abs)
        if weak:
            return max(weak, key=abs)
        return 0.0

    def _extract_explicit_cash_balance(self, row: dict[str, Any]) -> float | None:
        explicit = self._numeric_from_value(
            self._pick(
                row,
                "СуммаОстаток",
                "СуммаКонечныйОстаток",
                "КонечныйОстатокСумма",
                "СуммаОстатокКонечный",
                "ОстатокСумма",
                "КонечныйОстаток",
                "ОстатокКонечный",
                "AmountBalance",
                "AmountClosingBalance",
                "EndingBalanceAmount",
                "EndingBalance",
                "ClosingBalance",
                "BalanceAmount",
                "CashBalance",
            )
        )
        if explicit is not None:
            return explicit

        strong: list[float] = []
        closing_candidates: list[float] = []
        generic_candidates: list[float] = []
        weak: list[float] = []
        for key, value in row.items():
            numeric = self._numeric_from_value(value)
            if numeric is None:
                continue

            key_l = key.lower()
            if self._non_balance_field_key(key_l):
                continue

            has_balance_marker = (
                "остат" in key_l
                or "balance" in key_l
                or "closing" in key_l
                or "ending" in key_l
            )
            if not has_balance_marker:
                continue

            is_opening = (
                "начал" in key_l
                or "opening" in key_l
            )
            if is_opening:
                continue

            has_money_marker = (
                "сумм" in key_l
                or "amount" in key_l
                or "денеж" in key_l
                or "money" in key_l
                or "cash" in key_l
            )
            is_closing = (
                "конеч" in key_l
                or "closing" in key_l
                or "ending" in key_l
            )
            if has_money_marker:
                strong.append(numeric)
                if is_closing:
                    closing_candidates.append(numeric)
                else:
                    generic_candidates.append(numeric)
            else:
                weak.append(numeric)

        if closing_candidates:
            return max(closing_candidates, key=abs)
        if generic_candidates:
            return max(generic_candidates, key=abs)
        if strong:
            return max(strong, key=abs)
        if weak:
            return max(weak, key=abs)
        return None

    def _extract_row_datetime(self, row: dict[str, Any]) -> datetime | None:
        return self._parse_odata_datetime(
            self._pick(
                row,
                "Период",
                "Period",
                "Дата",
                "Date",
                "МоментВремени",
                "Moment",
            )
        )

    def _extract_cash_movement_delta(self, row: dict[str, Any]) -> float | None:
        income = self._numeric_from_value(
            self._pick(
                row,
                "Приход",
                "СуммаПриход",
                "СуммаПрихода",
                "Income",
                "InAmount",
                "Debit",
                "DebitAmount",
            )
        )
        expense = self._numeric_from_value(
            self._pick(
                row,
                "Расход",
                "СуммаРасход",
                "СуммаРасхода",
                "Expense",
                "OutAmount",
                "Credit",
                "CreditAmount",
            )
        )
        if income is not None or expense is not None:
            return (income or 0.0) - (expense or 0.0)

        movement_amount = self._numeric_from_value(
            self._pick(
                row,
                "СуммаДвижения",
                "Сумма",
                "AmountMovement",
                "Amount",
            )
        )
        if movement_amount is None:
            return None

        movement_kind = (
            self._as_text(
                self._pick(
                    row,
                    "ВидДвижения",
                    "ВидДвиж",
                    "RecordType",
                    "MovementType",
                    "TypeOfMovement",
                )
            )
            or ""
        ).strip().lower()

        if not movement_kind:
            return movement_amount

        expense_markers = ("расход", "expense", "out", "credit", "withdraw")
        income_markers = ("приход", "income", "in", "debit", "receipt")

        if any(marker in movement_kind for marker in expense_markers):
            return -abs(movement_amount)
        if any(marker in movement_kind for marker in income_markers):
            return abs(movement_amount)
        return movement_amount

    def _non_balance_field_key(self, key_l: str) -> bool:
        skip_markers = (
            "_key",
            "ref",
            "link",
            "guid",
            "date",
            "period",
            "number",
            "line",
            "номер",
            "строк",
            "version",
        )
        return any(marker in key_l for marker in skip_markers)

    def _numeric_from_value(self, value: Any) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            normalized = value.strip().replace(" ", "").replace(",", ".")
            if not normalized:
                return None
            if not re.fullmatch(r"[-+]?\d*\.?\d+", normalized):
                return None
            try:
                return float(normalized)
            except ValueError:
                return None
        return None

    def _odata_nomenclature_balance_entities(self) -> list[str]:
        return self._odata_entity_candidates(
            prefixes=("AccumulationRegister_", "InformationRegister_"),
            markers=("остат", "stock", "запас", "товар", "номенклат"),
            fallback=(
                "AccumulationRegister_ТоварыНаСкладах",
                "AccumulationRegister_Запасы",
                "AccumulationRegister_ТоварыОрганизаций",
                "InformationRegister_ОстаткиТоваров",
            ),
        )

    def _odata_cash_desk_entities(self) -> list[str]:
        return self._odata_entity_candidates(
            prefixes=("Catalog_",),
            markers=("касс", "cash"),
            fallback=(
                "Catalog_Кассы",
                "Catalog_КассаККМ",
                "Catalog_CashDesk",
                "Catalog_CashDesks",
            ),
        )

    def _odata_cash_balance_entities(self) -> list[str]:
        return self._odata_entity_candidates(
            prefixes=("AccumulationRegister_", "InformationRegister_", "AccountingRegister_"),
            markers=("касс", "cash", "денеж", "money", "остат"),
            fallback=(
                "AccumulationRegister_ДенежныеСредства",
                "AccumulationRegister_ДенежныеСредстваВКассах",
                "InformationRegister_ОстаткиДенежныхСредств",
                "AccountingRegister_Хозрасчетный",
            ),
        )

    def _odata_entity_candidates(
        self,
        *,
        prefixes: tuple[str, ...],
        markers: tuple[str, ...],
        fallback: tuple[str, ...] = (),
    ) -> list[str]:
        metadata_candidates: list[str] = []
        for entity_name in self._odata_entity_set_names_from_metadata():
            lower_name = entity_name.lower()
            if prefixes and not any(lower_name.startswith(prefix.lower()) for prefix in prefixes):
                continue
            if markers and not any(marker in lower_name for marker in markers):
                continue
            metadata_candidates.append(entity_name)

        deduped: list[str] = []
        seen: set[str] = set()
        for candidate in [*metadata_candidates, *fallback]:
            if candidate in seen:
                continue
            seen.add(candidate)
            deduped.append(candidate)
        return deduped

    def _odata_read_entity_rows(
        self,
        *,
        entity: str,
        top: int,
        select_fields: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, str | int] = {
            "$format": "json",
            "$top": max(1, top),
        }
        if select_fields:
            params["$select"] = ",".join(select_fields)

        response = self._request_odata(
            "GET",
            f"/{entity}",
            params=params,
            timeout_seconds=self._line_request_timeout_seconds(),
        )
        if response.status_code == 400 and select_fields:
            params.pop("$select", None)
            response = self._request_odata(
                "GET",
                f"/{entity}",
                params=params,
                timeout_seconds=self._line_request_timeout_seconds(),
            )

        if response.status_code in {400, 404}:
            return []
        if response.status_code != 200:
            logger.warning("OData entity read failed for %s status=%s", entity, response.status_code)
            return []

        payload = response.json()
        rows = self._odata_items(payload)
        if rows:
            return rows
        return self._extract_nested_odata_items(payload)

    def _synthetic_entity_id(self, *, prefix: str, name: str) -> str:
        normalized_name = name.strip()
        if not normalized_name:
            normalized_name = "unknown"
        return f"{prefix}:{quote(normalized_name, safe='')}"

    def _restore_name_from_key(self, name_key: str) -> str:
        restored = name_key.strip()
        if not restored:
            return "Unknown"
        return restored[0].upper() + restored[1:]

    def _odata_counterparty_keys(self, inn: str) -> list[str]:
        cache_scope = self._odata_metadata_cache_key()
        cache_key = (cache_scope, inn)
        now = time.monotonic()
        cached = _ODATA_COUNTERPARTY_KEYS_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return list(cached[1])

        filter_expr = f"{settings.onec_odata_counterparty_inn_field} eq '{self._odata_escape(inn)}'"
        params = {
            "$format": "json",
            "$filter": filter_expr,
            "$select": settings.onec_odata_counterparty_key_field,
            "$top": max(1, settings.onec_odata_top),
        }
        response = self._request_odata("GET", f"/{settings.onec_odata_counterparty_entity}", params=params)
        if response.status_code != 200:
            raise OneCIntegrationError(
                f"1C OData counterparty query failed with status {response.status_code}"
            )

        keys: set[str] = set()
        for row in self._odata_items(response.json()):
            key = self._normalize_guid(
                self._pick(row, settings.onec_odata_counterparty_key_field, "Ref_Key")
            )
            if key:
                keys.add(key)
        resolved_keys = sorted(keys)
        _ODATA_COUNTERPARTY_KEYS_CACHE[cache_key] = (
            now + _ODATA_CACHE_TTL_SECONDS,
            resolved_keys,
        )
        return resolved_keys

    def _odata_entities(self) -> dict[DocType, str]:
        entities: dict[DocType, str | None] = {
            DocType.invoice: settings.onec_odata_entity_invoice,
            DocType.expense: settings.onec_odata_entity_expense,
            DocType.receipt: settings.onec_odata_entity_receipt,
            DocType.waybill: settings.onec_odata_entity_waybill,
            DocType.act: settings.onec_odata_entity_act,
            DocType.upd: settings.onec_odata_entity_upd,
            DocType.sf: settings.onec_odata_entity_sf,
            DocType.payment: settings.onec_odata_entity_payment,
        }
        return {doc_type: entity for doc_type, entity in entities.items() if entity}

    def _odata_entity_rows(
        self,
        *,
        entity: str,
        counterparty_keys: list[str],
        filters: DocumentFilters,
    ) -> list[dict[str, Any]]:
        max_rows = max(1, settings.onec_odata_max_rows)
        top = max(1, settings.onec_odata_top)
        skip = 0
        all_rows: list[dict[str, Any]] = []

        while len(all_rows) < max_rows:
            params: dict[str, str | int] = {
                "$format": "json",
                "$top": top,
                "$skip": skip,
            }

            filter_expr = self._odata_doc_filter(counterparty_keys=counterparty_keys, filters=filters)
            if filter_expr:
                params["$filter"] = filter_expr

            response = self._request_odata("GET", f"/{entity}", params=params)
            if response.status_code != 200:
                raise OneCIntegrationError(
                    f"1C OData list query failed for {entity} with status {response.status_code}"
                )

            rows = self._odata_items(response.json())
            if not rows:
                break

            all_rows.extend(rows)
            if len(rows) < top:
                break

            skip += top

        return all_rows[:max_rows]

    def _odata_doc_filter(self, *, counterparty_keys: list[str], filters: DocumentFilters) -> str:
        expressions: list[str] = []

        counterparty_field = settings.onec_odata_document_counterparty_key_field
        counterparty_expr = " or ".join(
            f"{counterparty_field} eq guid'{key}'" for key in counterparty_keys
        )
        if counterparty_expr:
            expressions.append(f"({counterparty_expr})")

        date_field = settings.onec_odata_document_date_field
        if filters.date_from:
            expressions.append(f"{date_field} ge datetime'{filters.date_from.isoformat()}T00:00:00'")
        if filters.date_to:
            expressions.append(f"{date_field} le datetime'{filters.date_to.isoformat()}T23:59:59'")
        if filters.number:
            number_field = settings.onec_odata_document_number_field
            expressions.append(f"substringof('{self._odata_escape(filters.number)}', {number_field})")

        return " and ".join(expressions)

    def _odata_get_by_guid(self, *, entity: str, guid: str) -> dict[str, Any] | None:
        response = self._request_odata(
            "GET",
            f"/{entity}",
            params={
                "$format": "json",
                "$top": 1,
                "$filter": f"Ref_Key eq guid'{guid}'",
            },
        )
        if response.status_code != 200:
            raise OneCIntegrationError(
                f"1C OData details query failed for {entity} with status {response.status_code}"
            )

        items = self._odata_items(response.json())
        return items[0] if items else None

    def _odata_lines(
        self,
        *,
        entity: str,
        guid: str,
        row: dict[str, Any] | None = None,
    ) -> list[DocumentLineOut]:
        response_errors: list[str] = []
        best_lines: list[DocumentLineOut] = []
        best_score = -1

        deferred_rows = self._odata_rows_from_deferred_links(entity=entity, guid=guid, row=row)
        if deferred_rows:
            deferred_lines, score = self._parse_line_rows(deferred_rows)
            if deferred_lines:
                best_lines = deferred_lines
                best_score = score
                if score >= 2:
                    return self._hydrate_line_item_names(best_lines)

        table_entities = self._odata_table_part_entities(entity=entity, row=row)
        for table_entity in table_entities[:_MAX_TABLE_ENTITIES_PER_LOOKUP]:
            rows, errors = self._odata_read_table_part_rows(table_entity=table_entity, guid=guid)
            response_errors.extend(errors)
            if not rows:
                continue

            parsed_lines, score = self._parse_line_rows(rows)
            if not parsed_lines:
                continue

            if score > best_score or (score == best_score and len(parsed_lines) > len(best_lines)):
                best_lines = parsed_lines
                best_score = score

            # Stop probing once we have a high-confidence line set.
            if score >= 2:
                break

        if not best_lines:
            logger.warning(
                "No OData table-part rows for doc %s in entity %s (table_entities=%s, errors=%s)",
                guid,
                entity,
                ",".join(table_entities[:8]) if table_entities else "none",
                "; ".join(response_errors[:3]) if response_errors else "none",
            )
            return []

        return self._hydrate_line_item_names(best_lines)

    def _parse_line_rows(self, rows: list[dict[str, Any]]) -> tuple[list[DocumentLineOut], int]:
        parsed_lines: list[DocumentLineOut] = []
        for index, section_row in enumerate(rows, start=1):
            line = self._odata_to_line(row=section_row, fallback_line_no=index)
            if line is not None:
                parsed_lines.append(line)

        if not parsed_lines:
            return [], -1

        parsed_lines = self._dedupe_lines(parsed_lines)
        score = self._line_quality_score(parsed_lines)
        if score > 0:
            informative = [line for line in parsed_lines if self._line_is_informative(line)]
            if informative:
                parsed_lines = informative

        parsed_lines.sort(key=lambda item: item.line_no)
        return parsed_lines, score

    def _line_request_timeout_seconds(self) -> float:
        return max(3.0, min(8.0, float(settings.onec_timeout_seconds)))

    def _odata_rows_from_deferred_links(
        self,
        *,
        entity: str,
        guid: str,
        row: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        if not row:
            return []

        top = min(120, max(40, settings.onec_odata_top // 2))
        deferred_uris: list[str] = []
        seen: set[str] = set()

        for section_name, value in row.items():
            if not isinstance(value, dict):
                continue
            deferred = value.get("__deferred")
            if not isinstance(deferred, dict):
                continue

            uri = deferred.get("uri")
            if not isinstance(uri, str) or not uri:
                continue

            if not (
                self._section_name_looks_like_lines(section_name)
                or self._deferred_uri_looks_like_lines(uri=uri, entity=entity, guid=guid)
            ):
                continue

            normalized_uri = self._normalize_deferred_uri(uri)
            if normalized_uri in seen:
                continue

            seen.add(normalized_uri)
            deferred_uris.append(normalized_uri)

        rows: list[dict[str, Any]] = []
        for deferred_uri in deferred_uris[:3]:
            response = self._request_odata(
                "GET",
                deferred_uri,
                params={
                    "$format": "json",
                    "$top": top,
                },
                timeout_seconds=self._line_request_timeout_seconds(),
            )
            if response.status_code != 200:
                continue

            payload = response.json()
            section_rows = self._odata_items(payload)
            if not section_rows:
                section_rows = self._extract_nested_odata_items(payload)
            if section_rows:
                rows.extend(section_rows)

        return rows

    def _hydrate_line_item_names(self, lines: list[DocumentLineOut]) -> list[DocumentLineOut]:
        if not lines:
            return lines

        cache_scope = self._odata_metadata_cache_key()
        unresolved_keys: set[str] = set()

        for line in lines:
            item_key = self._normalize_guid(line.item_code)
            if not item_key and line.item_name and self._looks_like_guid_text(line.item_name):
                item_key = self._normalize_guid(line.item_name)
                if item_key:
                    line.item_code = item_key
            if not item_key:
                continue

            if line.item_name and not self._looks_like_guid_text(line.item_name):
                _ODATA_ITEM_NAME_CACHE[(cache_scope, item_key)] = line.item_name
                continue

            cached_name = _ODATA_ITEM_NAME_CACHE.get((cache_scope, item_key))
            if cached_name:
                line.item_name = cached_name
                continue

            unresolved_keys.add(item_key)

        if unresolved_keys:
            resolved_names = self._resolve_item_names_by_key(unresolved_keys)
            for line in lines:
                item_key = self._normalize_guid(line.item_code)
                if not item_key:
                    continue
                resolved = resolved_names.get(item_key)
                if resolved:
                    line.item_name = resolved

        return lines

    def _resolve_item_names_by_key(self, item_keys: set[str]) -> dict[str, str]:
        if not item_keys:
            return {}

        remaining = set(item_keys)
        resolved: dict[str, str] = {}
        cache_scope = self._odata_metadata_cache_key()

        for entity in self._odata_nomenclature_entities():
            if not remaining:
                break

            pending_keys = sorted(remaining)
            for chunk_start in range(0, len(pending_keys), 25):
                chunk = pending_keys[chunk_start:chunk_start + 25]
                if not chunk:
                    continue

                filter_expr = " or ".join(f"Ref_Key eq guid'{guid}'" for guid in chunk)
                request_params = {
                    "$format": "json",
                    "$top": max(1, len(chunk)),
                    "$select": "Ref_Key,Description,Наименование,Name,presentation,Presentation",
                    "$filter": f"({filter_expr})",
                }

                response = self._request_odata(
                    "GET",
                    f"/{entity}",
                    params=request_params,
                    timeout_seconds=self._line_request_timeout_seconds(),
                )
                if response.status_code == 400:
                    request_params.pop("$select", None)
                    response = self._request_odata(
                        "GET",
                        f"/{entity}",
                        params=request_params,
                        timeout_seconds=self._line_request_timeout_seconds(),
                    )

                if response.status_code in {400, 404}:
                    break
                if response.status_code != 200:
                    continue

                for row in self._odata_items(response.json()):
                    item_key = self._normalize_guid(self._pick(row, "Ref_Key", "ref_key"))
                    if not item_key or item_key not in remaining:
                        continue

                    item_name = self._as_text(
                        self._pick(
                            row,
                            "Description",
                            "description",
                            "Наименование",
                            "Name",
                            "presentation",
                            "Presentation",
                        )
                    )
                    if not item_name or self._looks_like_guid_text(item_name):
                        continue

                    resolved[item_key] = item_name
                    remaining.discard(item_key)
                    _ODATA_ITEM_NAME_CACHE[(cache_scope, item_key)] = item_name

        return resolved

    def _odata_nomenclature_entities(self) -> list[str]:
        metadata_candidates: list[str] = []
        markers = ("номенклат", "товар", "product", "item", "nomencl")
        for entity_name in self._odata_entity_set_names_from_metadata():
            entity_name_l = entity_name.lower()
            if not entity_name_l.startswith("catalog_"):
                continue
            if any(marker in entity_name_l for marker in markers):
                metadata_candidates.append(entity_name)

        fallback_candidates = [
            "Catalog_Номенклатура",
            "Catalog_Товары",
            "Catalog_Nomenclature",
            "Catalog_Items",
            "Catalog_Products",
        ]

        deduped: list[str] = []
        seen: set[str] = set()
        for candidate in [*metadata_candidates, *fallback_candidates]:
            if candidate in seen:
                continue
            seen.add(candidate)
            deduped.append(candidate)
        return deduped

    def _odata_table_part_entities(self, *, entity: str, row: dict[str, Any] | None = None) -> list[str]:
        entity_set_names = self._odata_entity_set_names_from_metadata()
        prefix = f"{entity}_"
        table_entities: list[str] = []

        from_metadata = [name for name in entity_set_names if name.startswith(prefix)]
        for name in from_metadata:
            suffix = name[len(prefix):]
            if self._section_name_looks_like_lines(suffix):
                table_entities.append(name)

        # If metadata is incomplete, fall back to common 1C table-part names.
        if not table_entities:
            default_suffixes = ("Товары", "Услуги", "ТоварыУслуги", "Запасы", "Материалы", "Продукция")
            for suffix in default_suffixes:
                table_entities.append(f"{entity}_{suffix}")

        if row:
            for key, value in row.items():
                if not self._section_name_looks_like_lines(key):
                    continue
                if not (
                    isinstance(value, dict)
                    and isinstance(value.get("__deferred"), dict)
                ):
                    continue
                candidate = f"{entity}_{key}"
                if candidate not in table_entities:
                    table_entities.append(candidate)

        # keep stable order and unique values
        deduped: list[str] = []
        seen: set[str] = set()
        for name in table_entities:
            if name in seen:
                continue
            seen.add(name)
            deduped.append(name)
        deduped.sort(key=self._table_entity_priority)
        return deduped

    def _table_entity_priority(self, entity_name: str) -> int:
        entity_name_l = entity_name.lower()
        markers = (
            "товары",
            "запасы",
            "товарыуслуги",
            "услуги",
            "материалы",
            "продукция",
            "lines",
            "items",
        )
        for index, marker in enumerate(markers):
            if marker in entity_name_l:
                return index
        return len(markers)

    def _odata_read_table_part_rows(
        self,
        *,
        table_entity: str,
        guid: str,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        owner_fields = (
            "Ref_Key",
            "Recorder_Key",
            "Ссылка_Key",
            "Owner_Key",
            "Document_Key",
        )
        cache_scope = self._odata_metadata_cache_key()
        owner_cache_key = (cache_scope, table_entity)
        cached_owner_field = _ODATA_TABLE_OWNER_FIELD_CACHE.get(owner_cache_key)

        ordered_owner_fields = list(owner_fields)
        if cached_owner_field and cached_owner_field in owner_fields:
            ordered_owner_fields = [
                cached_owner_field,
                *[field for field in owner_fields if field != cached_owner_field],
            ]

        filtered_top = min(120, max(30, settings.onec_odata_top // 2))
        bulk_top = min(120, max(50, settings.onec_odata_top // 2))
        errors: list[str] = []

        for owner_field in ordered_owner_fields:
            response = self._request_odata(
                "GET",
                f"/{table_entity}",
                params={
                    "$format": "json",
                    "$top": filtered_top,
                    "$filter": f"{owner_field} eq guid'{guid}'",
                },
                timeout_seconds=self._line_request_timeout_seconds(),
            )
            if response.status_code == 200:
                rows = self._odata_items(response.json())
                if rows:
                    _ODATA_TABLE_OWNER_FIELD_CACHE[owner_cache_key] = owner_field
                    return rows, errors
                continue
            if response.status_code in {400, 404}:
                # field/entity may not exist in this 1C config; try next.
                continue
            errors.append(f"{table_entity}:{owner_field} status={response.status_code}")

        # Last resort: read limited slice and filter client-side by doc GUID.
        response = self._request_odata(
            "GET",
            f"/{table_entity}",
            params={
                "$format": "json",
                "$top": bulk_top,
            },
            timeout_seconds=self._line_request_timeout_seconds(),
        )
        if response.status_code == 200:
            rows = self._odata_items(response.json())
            filtered = [item for item in rows if self._row_references_guid(item, guid)]
            if filtered:
                return filtered, errors
            return [], errors
        if response.status_code not in {400, 404}:
            errors.append(f"{table_entity}:bulk status={response.status_code}")
        return [], errors

    def _dedupe_lines(self, lines: list[DocumentLineOut]) -> list[DocumentLineOut]:
        seen: set[tuple[int, str, float, float]] = set()
        deduped: list[DocumentLineOut] = []
        for line in lines:
            fingerprint = (
                line.line_no,
                line.item_name,
                float(line.quantity),
                float(line.line_amount),
            )
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            deduped.append(line)
        return deduped

    def _line_quality_score(self, lines: list[DocumentLineOut]) -> int:
        score = 0
        for line in lines:
            if self._line_is_informative(line):
                score += 2
            elif line.quantity or line.unit_price or line.line_amount:
                score += 1
        return score

    def _line_is_informative(self, line: DocumentLineOut) -> bool:
        has_amount = bool(line.quantity or line.unit_price or line.line_amount)
        if not has_amount:
            return False

        name = (line.item_name or "").strip()
        if not name:
            return False
        if re.fullmatch(r"(?i)line\s*\d+", name):
            return False
        if self._looks_like_guid_text(name):
            return False
        return True

    def _odata_to_summary(self, *, row: dict[str, Any], doc_type: DocType) -> DocumentSummary | None:
        doc_id = self._normalize_guid(self._pick(row, "Ref_Key", "ref_key"))
        if doc_id is None:
            return None

        dt = self._parse_odata_datetime(
            self._pick(row, settings.onec_odata_document_date_field, "Date", "date")
        )
        if dt is None:
            dt = datetime.now(timezone.utc)

        number = self._as_text(
            self._pick(row, settings.onec_odata_document_number_field, "Number", "number")
        ) or doc_id[:8]

        total_amount = self._to_float(
            self._pick(row, settings.onec_odata_document_total_field, "TotalAmount", "Amount", "Сумма")
        )

        currency_raw = self._pick(
            row,
            settings.onec_odata_document_currency_field,
            "Currency",
            "Валюта",
        )
        currency = self._currency_code(currency_raw)

        status = self._status_from_row(row)
        order_status_value = self._pick(
            row,
            "OrderStatus",
            "OrderState",
            "СостояниеЗаказа",
            "СтатусЗаказа",
            "Состояние",
            "Статус",
        )
        order_status = (
            self._as_entity_name(order_status_value)
            or self._resolve_deferred_entity_name(order_status_value)
            or self._as_text(order_status_value)
        )
        if order_status and self._looks_like_guid_text(order_status):
            order_status = None
        contract = self._as_text(
            self._pick(row, settings.onec_odata_document_contract_field, "Contract", "Contract_Key")
        )
        comment = self._as_text(
            self._pick(row, settings.onec_odata_document_comment_field, "Comment")
        )

        return DocumentSummary(
            id=doc_id,
            date=dt.date(),
            number=number,
            type=doc_type,
            totalAmount=total_amount,
            currency=currency,
            status=status,
            orderStatus=order_status,
            contractName=contract,
            warehouseOrObject=None,
            comment=comment,
            lastChangedAt=dt,
        )

    def _odata_to_details(
        self,
        *,
        row: dict[str, Any],
        doc_type: DocType,
        lines: list[DocumentLineOut],
    ) -> DocumentDetails | None:
        summary = self._odata_to_summary(row=row, doc_type=doc_type)
        if summary is None:
            return None

        counterparty_field_value = self._pick(
            row,
            settings.onec_odata_document_counterparty_name_field,
            "Контрагент",
            "Партнер",
            "Counterparty",
            "Partner",
            "Customer",
        )
        counterparty_key_value = self._pick(
            row,
            settings.onec_odata_document_counterparty_key_field,
            "Counterparty_Key",
            "Контрагент_Key",
            "Партнер_Key",
            "Partner_Key",
        )
        counterparty = (
            self._as_entity_name(counterparty_field_value)
            or self._resolve_deferred_entity_name(counterparty_field_value)
            or self._resolve_counterparty_name_by_key(counterparty_key_value)
            or self._as_text(counterparty_key_value)
            or "Counterparty"
        )

        vat_total_raw = self._pick(row, "VATTotal", "СуммаНДС")
        vat_total = self._to_float(vat_total_raw) if vat_total_raw is not None else None

        return DocumentDetails(
            **summary.model_dump(by_alias=True),
            counterpartyName=counterparty,
            contractNumber=self._as_text(
                self._pick(row, settings.onec_odata_document_contract_field, "Contract")
            ),
            paymentStatus=self._as_text(self._pick(row, "PaymentStatus", "СостояниеОплаты")),
            vatTotal=vat_total,
            lines=lines,
        )

    def _odata_to_line(self, *, row: dict[str, Any], fallback_line_no: int) -> DocumentLineOut | None:
        line_no = self._to_int(
            self._pick(
                row,
                "LineNumber",
                "lineNumber",
                "НомерСтроки",
                "НомерСтрокиТЧ",
                "LineNo",
                "line_no",
            )
        )
        if line_no is None:
            line_no = fallback_line_no

        item_reference = self._pick(
            row,
            "Item",
            "Номенклатура",
            "НоменклатураСсылка",
            "Product",
            "Товар",
        )
        item_label_value = self._pick(
            row,
            "Description",
            "Наименование",
            "Содержание",
        )

        item_code = self._as_text(
            self._pick(
                row,
                "Item_Key",
                "Номенклатура_Key",
                "НоменклатураСсылка_Key",
                "Product_Key",
                "Товар_Key",
            )
        )
        if not item_code:
            item_code = self._normalize_guid(item_reference)
        if not item_code and isinstance(item_reference, dict):
            deferred = item_reference.get("__deferred")
            if isinstance(deferred, dict):
                item_code = self._normalize_guid(deferred.get("uri"))

        item_name = (
            self._as_entity_name(item_reference)
            or self._as_entity_name(item_label_value)
            or self._as_text(item_reference)
            or self._as_text(item_label_value)
            or f"Line {line_no}"
        )
        if not item_code:
            item_code = self._normalize_guid(item_name)

        quantity = self._to_float(
            self._pick(
                row,
                "Quantity",
                "Количество",
                "КоличествоУпаковок",
                "Qty",
                "quantity",
            )
        )
        unit_price = self._to_float(
            self._pick(
                row,
                "Price",
                "Цена",
                "ЦенаЗаЕдиницу",
                "UnitPrice",
                "unitPrice",
            )
        )
        line_amount = self._to_float(
            self._pick(
                row,
                "Amount",
                "Сумма",
                "СуммаБезНДС",
                "СуммаСНДС",
                "LineAmount",
                "lineAmount",
            )
        )
        if line_amount == 0 and quantity and unit_price:
            line_amount = quantity * unit_price

        vat_amount = self._to_float(
            self._pick(
                row,
                "VATAmount",
                "СуммаНДС",
                "VAT",
                "НДС",
            )
        )
        unit_reference = self._pick(
            row,
            "Unit",
            "Единица",
            "ЕдИзм",
            "UOM",
            "Uom",
            "UnitOfMeasure",
            "ЕдиницаИзмерения",
            "ЕдиницаХраненияОстатков",
        )
        unit_label = self._pick(
            row,
            "UnitName",
            "ЕдиницаНаименование",
            "НаименованиеЕдиницыИзмерения",
            "UOMDescription",
        )
        unit = (
            self._as_entity_name(unit_reference)
            or self._resolve_deferred_entity_name(unit_reference)
            or self._as_entity_name(unit_label)
            or self._as_text(unit_label)
            or self._as_text(unit_reference)
        )
        if unit and self._looks_like_guid_text(unit):
            unit = None

        return DocumentLineOut(
            lineNo=line_no,
            itemCode=item_code,
            itemName=item_name,
            quantity=quantity,
            unit=unit,
            unitPrice=unit_price,
            lineAmount=line_amount,
            vatRate=self._as_text(self._pick(row, "VATRate", "СтавкаНДС", "НДСПроцент")),
            vatAmount=vat_amount,
        )

    def _apply_post_filters(
        self,
        *,
        summaries: list[DocumentSummary],
        filters: DocumentFilters,
    ) -> list[DocumentSummary]:
        result = summaries

        if filters.status:
            result = [item for item in result if item.status == filters.status]

        if filters.search:
            term = filters.search.lower().strip()
            result = [
                item
                for item in result
                if term in item.number.lower()
                or term in (item.comment or "").lower()
                or term in (item.contract_name or "").lower()
            ]

        if filters.amount_from is not None:
            result = [item for item in result if item.total_amount >= filters.amount_from]
        if filters.amount_to is not None:
            result = [item for item in result if item.total_amount <= filters.amount_to]

        return result

    def _request_odata(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        *,
        timeout_seconds: float | None = None,
        accept: str = "application/json",
    ) -> httpx.Response:
        base_url = settings.onec_odata_base_url
        if not base_url:
            raise OneCIntegrationError("ONEC_ODATA_BASE_URL is not configured")

        auth: tuple[str, str] | None = None
        if settings.onec_basic_username and settings.onec_basic_password:
            auth = (settings.onec_basic_username, settings.onec_basic_password)

        headers = {"Accept": accept}
        if settings.onec_service_token:
            headers["Authorization"] = f"Bearer {settings.onec_service_token}"

        # Some 1C OData endpoints fail when spaces in $filter are encoded as '+'.
        # Build query manually to force percent-encoding (%20) for spaces.
        if path.startswith("http://") or path.startswith("https://"):
            url = path
        else:
            url = f"{base_url.rstrip('/')}{path}"
        if params:
            query_parts: list[str] = []
            for key, value in params.items():
                encoded_key = quote(str(key), safe="$")
                encoded_value = quote(str(value), safe="'(),:")
                query_parts.append(f"{encoded_key}={encoded_value}")
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}{'&'.join(query_parts)}"

        resolved_timeout = timeout_seconds
        if resolved_timeout is None:
            resolved_timeout = settings.onec_timeout_seconds
        resolved_timeout = max(1.0, float(resolved_timeout))

        try:
            client = _shared_http_client(
                timeout_seconds=max(1, int(settings.onec_timeout_seconds)),
                verify_tls=settings.onec_verify_tls,
            )
            response = client.request(
                method=method,
                url=url,
                headers=headers,
                auth=auth,
                timeout=resolved_timeout,
            )
        except httpx.HTTPError as exc:
            raise OneCIntegrationError("Cannot reach 1C OData endpoint") from exc

        return response

    def _resolve_deferred_entity_name(self, value: Any) -> str | None:
        if not isinstance(value, dict):
            return None

        deferred = value.get("__deferred")
        if not isinstance(deferred, dict):
            return None

        uri = deferred.get("uri")
        if not isinstance(uri, str) or not uri:
            return None

        try:
            response = self._request_odata("GET", self._normalize_deferred_uri(uri), params={"$format": "json"})
        except OneCIntegrationError:
            return None

        if response.status_code != 200:
            return None

        entity = self._odata_single(response.json())
        if not entity:
            return None

        return self._as_text(
            self._pick(
                entity,
                "Description",
                "description",
                "Наименование",
                "Name",
                "presentation",
                "Presentation",
            )
        )

    def _resolve_counterparty_name_by_key(self, key_value: Any) -> str | None:
        key_guid = self._normalize_guid(key_value)
        if not key_guid:
            return None

        cache_key = (self._odata_metadata_cache_key(), key_guid)
        now = time.monotonic()
        cached = _ODATA_COUNTERPARTY_NAME_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return cached[1]

        params = {
            "$format": "json",
            "$top": 1,
            "$filter": f"{settings.onec_odata_counterparty_key_field} eq guid'{key_guid}'",
        }
        response = self._request_odata(
            "GET",
            f"/{settings.onec_odata_counterparty_entity}",
            params=params,
        )
        if response.status_code != 200:
            return None

        counterparty = self._odata_single(response.json())
        if not counterparty:
            return None

        resolved_name = self._as_text(
            self._pick(
                counterparty,
                "Description",
                "description",
                "Наименование",
                "Name",
                "presentation",
                "Presentation",
            )
        )
        if resolved_name:
            _ODATA_COUNTERPARTY_NAME_CACHE[cache_key] = (
                now + _ODATA_CACHE_TTL_SECONDS,
                resolved_name,
            )
        return resolved_name

    def _normalize_deferred_uri(self, uri: str) -> str:
        if uri.startswith("http://") or uri.startswith("https://"):
            base_url = settings.onec_odata_base_url or ""
            base = base_url.rstrip("/")
            if uri.startswith(base):
                return uri[len(base):] or "/"

            # Keep absolute URI untouched for cross-host proxies.
            return uri

        if uri.startswith("/"):
            return uri

        return f"/{uri}"

    def _odata_metadata_cache_key(self) -> str:
        base_url = (settings.onec_odata_base_url or "").rstrip("/")
        return base_url

    def _odata_metadata_root(self) -> ET.Element | None:
        if self._odata_metadata_root_cache is not None:
            return self._odata_metadata_root_cache

        cache_key = self._odata_metadata_cache_key()
        cached_root = _ODATA_METADATA_ROOT_CACHE.get(cache_key)
        if cached_root is not None:
            self._odata_metadata_root_cache = cached_root
            return cached_root

        try:
            response = self._request_odata("GET", "/$metadata")
        except OneCIntegrationError:
            return None

        if response.status_code != 200:
            return None

        try:
            root = ET.fromstring(response.text)
        except ET.ParseError:
            return None

        self._odata_metadata_root_cache = root
        _ODATA_METADATA_ROOT_CACHE[cache_key] = root
        return root

    def _odata_entity_set_names_from_metadata(self) -> list[str]:
        if self._odata_metadata_entity_sets_cache is not None:
            return self._odata_metadata_entity_sets_cache

        cache_key = self._odata_metadata_cache_key()
        cached_sets = _ODATA_METADATA_ENTITY_SETS_CACHE.get(cache_key)
        if cached_sets is not None:
            self._odata_metadata_entity_sets_cache = cached_sets
            return cached_sets

        root = self._odata_metadata_root()
        if root is None:
            self._odata_metadata_entity_sets_cache = []
            return []

        names: list[str] = []
        for entity_set in root.findall(".//{*}EntitySet"):
            name = entity_set.attrib.get("Name")
            if name:
                names.append(name)

        self._odata_metadata_entity_sets_cache = names
        _ODATA_METADATA_ENTITY_SETS_CACHE[cache_key] = names
        return names

    def _odata_metadata_sections(self, entity: str) -> list[str]:
        root = self._odata_metadata_root()
        if root is None:
            return []

        entity_type_name = self._metadata_entity_type_name(root=root, entity_set_name=entity)
        if not entity_type_name:
            return []

        for entity_type in root.findall(".//{*}EntityType"):
            if entity_type.attrib.get("Name") != entity_type_name:
                continue

            names: list[str] = []
            for nav in entity_type.findall("{*}NavigationProperty"):
                name = nav.attrib.get("Name")
                if name:
                    names.append(name)
            return names

        return []

    def _metadata_entity_type_name(self, *, root: ET.Element, entity_set_name: str) -> str | None:
        # 1C usually keeps entity set and entity type names identical, but
        # we still resolve via EntitySet for configs with custom mapping.
        for entity_set in root.findall(".//{*}EntitySet"):
            if entity_set.attrib.get("Name") != entity_set_name:
                continue
            entity_type = entity_set.attrib.get("EntityType")
            if entity_type:
                return entity_type.split(".")[-1]
            return entity_set_name

        return entity_set_name

    def _odata_expand_section_rows(self, *, entity: str, guid: str, section: str) -> list[dict[str, Any]]:
        if not self._section_name_looks_like_lines(section):
            return []

        try:
            response = self._request_odata(
                "GET",
                f"/{entity}",
                params={
                    "$format": "json",
                    "$top": 1,
                    "$filter": f"Ref_Key eq guid'{guid}'",
                    "$expand": section,
                },
            )
        except OneCIntegrationError:
            return []

        if response.status_code != 200:
            return []

        document = self._odata_single(response.json())
        if not document:
            return []

        return self._extract_nested_odata_items(document.get(section))

    def _odata_items(self, payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, dict):
            value = payload.get("value")
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]

            container = payload.get("d")
            if isinstance(container, dict):
                results = container.get("results")
                if isinstance(results, list):
                    return [item for item in results if isinstance(item, dict)]
                if results is None:
                    return [container]

            if "Ref_Key" in payload:
                return [payload]

        return []

    def _extract_nested_odata_items(self, payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]

        if isinstance(payload, dict):
            value = payload.get("value")
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]

            results = payload.get("results")
            if isinstance(results, list):
                return [item for item in results if isinstance(item, dict)]

            d = payload.get("d")
            if isinstance(d, dict):
                return self._extract_nested_odata_items(d)

        return []

    def _odata_single(self, payload: Any) -> dict[str, Any] | None:
        items = self._odata_items(payload)
        return items[0] if items else None

    def _odata_escape(self, value: str) -> str:
        return value.replace("'", "''")

    def _normalize_guid(self, value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, dict):
            return self._normalize_guid(
                self._pick(
                    value,
                    "Ref_Key",
                    "ref_key",
                    "guid",
                    "Guid",
                    "value",
                    "Value",
                    "uri",
                    "Uri",
                )
            )
        if isinstance(value, str):
            text = value.strip()
            # Support plain GUID, guid'...'-style fragments and URIs with embedded GUID.
            guid_match = re.search(
                r"(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                text,
            )
            if guid_match:
                try:
                    return str(UUID(guid_match.group(0)))
                except (ValueError, TypeError):
                    pass
        try:
            return str(UUID(str(value)))
        except (ValueError, TypeError):
            return None

    def _looks_like_guid_text(self, value: str) -> bool:
        return bool(
            re.fullmatch(
                r"(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                value.strip(),
            )
        )

    def _pick(self, row: dict[str, Any], *keys: str) -> Any:
        for key in keys:
            if key in row and row[key] is not None:
                return row[key]
        return None

    def _looks_like_line_row(self, row: dict[str, Any]) -> bool:
        keys = set(row.keys())
        direct_markers = {
            "LineNumber",
            "lineNumber",
            "НомерСтроки",
            "Quantity",
            "Количество",
            "Price",
            "Цена",
            "Amount",
            "Сумма",
            "Item",
            "Item_Key",
            "Номенклатура",
            "Номенклатура_Key",
        }
        if keys.intersection(direct_markers):
            return True

        lowered = {key.lower() for key in keys}
        if any(
            marker in lowered
            for marker in ("linenumber", "quantity", "price", "amount", "item")
        ):
            return True

        # Heuristic for custom 1C field names.
        fragments = ("номенклат", "товар", "колич", "цена", "сум", "ндс", "line", "qty", "price", "amount")
        for key in lowered:
            if any(fragment in key for fragment in fragments):
                return True

        return False

    def _deferred_uri_looks_like_lines(self, *, uri: str, entity: str, guid: str) -> bool:
        normalized = self._normalize_deferred_uri(uri).lower()

        likely_section_markers = (
            "товары",
            "услуги",
            "запасы",
            "продук",
            "позиц",
            "строк",
            "lines",
            "table",
            "таблич",
            "items",
        )
        if any(marker in normalized for marker in likely_section_markers):
            return True

        section_name = normalized.rsplit("/", maxsplit=1)[-1]
        return self._section_name_looks_like_lines(section_name)

    def _section_name_looks_like_lines(self, section: str) -> bool:
        section_l = section.lower()
        markers = (
            "товары",
            "услуги",
            "запасы",
            "продук",
            "позиц",
            "строк",
            "table",
            "таблич",
            "lines",
            "items",
        )
        return any(marker in section_l for marker in markers)

    def _row_references_guid(self, row: dict[str, Any], guid: str) -> bool:
        normalized_guid = self._normalize_guid(guid)
        if not normalized_guid:
            return False

        ref_keys = (
            "Recorder_Key",
            "Recorder",
            "Ссылка_Key",
            "Ссылка",
            "Документ_Key",
            "Документ",
            "Owner_Key",
            "Owner",
            "Document_Key",
            "Document",
            "Parent_Key",
            "Parent",
            "Ref_Key",
        )

        for key in ref_keys:
            value = row.get(key)
            if self._normalize_guid(value) == normalized_guid:
                return True

            if isinstance(value, dict):
                nested = self._pick(
                    value,
                    "Ref_Key",
                    "ref_key",
                    "Recorder_Key",
                    "Document_Key",
                    "Owner_Key",
                    "guid",
                    "Guid",
                    "value",
                    "Value",
                )
                if self._normalize_guid(nested) == normalized_guid:
                    return True

        for value in row.values():
            if isinstance(value, str) and self._normalize_guid(value) == normalized_guid:
                return True
            if isinstance(value, dict):
                for nested in value.values():
                    if self._normalize_guid(nested) == normalized_guid:
                        return True

        return False

    def _as_text(self, value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, dict):
            for key in (
                "presentation",
                "Presentation",
                "Description",
                "description",
                "name",
                "Name",
                "value",
                "Value",
                "Ref_Key",
            ):
                nested = value.get(key)
                if nested not in (None, ""):
                    return str(nested)
            return None
        if isinstance(value, (str, int, float)):
            text = str(value).strip()
            return text or None
        return None

    def _as_entity_name(self, value: Any) -> str | None:
        if isinstance(value, dict):
            text = self._as_text(
                self._pick(
                    value,
                    "presentation",
                    "Presentation",
                    "Description",
                    "description",
                    "Наименование",
                    "name",
                    "Name",
                    "value",
                    "Value",
                )
            )
            if not text or self._looks_like_guid_text(text):
                return None
            return text

        text = self._as_text(value)
        if not text or self._looks_like_guid_text(text):
            return None
        return text

    def _to_float(self, value: Any) -> float:
        if value is None:
            return 0.0
        if isinstance(value, bool):
            return 1.0 if value else 0.0
        if isinstance(value, (int, float)):
            return float(value)
        text = self._as_text(value)
        if not text:
            return 0.0
        normalized = text.replace(" ", "").replace(",", ".")
        try:
            return float(normalized)
        except ValueError:
            return 0.0

    def _to_int(self, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value)
        text = self._as_text(value)
        if not text:
            return None
        try:
            return int(float(text))
        except ValueError:
            return None

    def _to_bool(self, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        text = (self._as_text(value) or "").lower()
        return text in {"true", "1", "yes"}

    def _status_from_row(self, row: dict[str, Any]) -> DocStatus:
        if self._to_bool(self._pick(row, "DeletionMark", "deletionMark")):
            return DocStatus.canceled

        posted_field = settings.onec_odata_document_posted_field
        posted = self._to_bool(self._pick(row, posted_field, "Posted", "posted"))
        return DocStatus.posted if posted else DocStatus.not_posted

    def _currency_code(self, value: Any) -> str:
        text = self._as_text(value) or ""
        if re.fullmatch(r"[A-Z]{3}", text):
            return text
        if text in {"643", "RUB"}:
            return "RUB"
        return "RUB"

    def _parse_odata_datetime(self, value: Any) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            dt = value
        else:
            text = self._as_text(value)
            if not text:
                return None

            ms_match = re.match(r"^/Date\((?P<millis>\d+)([+-]\d+)?\)/$", text)
            if ms_match:
                millis = int(ms_match.group("millis"))
                dt = datetime.fromtimestamp(millis / 1000, tz=timezone.utc)
            else:
                iso_value = text.replace("Z", "+00:00")
                try:
                    dt = datetime.fromisoformat(iso_value)
                except ValueError:
                    return None

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt

    def _list_documents_local(
        self,
        allowed_org_ids: list[str],
        filters: DocumentFilters,
    ) -> DocumentListResult:
        stmt = select(Document).options(joinedload(Document.contract)).where(
            Document.organization_id.in_(allowed_org_ids)
        )

        if filters.doc_type:
            stmt = stmt.where(Document.type == filters.doc_type)
        if filters.status:
            stmt = stmt.where(Document.status == filters.status)
        if filters.date_from:
            stmt = stmt.where(Document.date >= filters.date_from)
        if filters.date_to:
            stmt = stmt.where(Document.date <= filters.date_to)
        if filters.number:
            stmt = stmt.where(Document.number.ilike(f"%{filters.number}%"))
        if filters.amount_from is not None:
            stmt = stmt.where(Document.total_amount >= filters.amount_from)
        if filters.amount_to is not None:
            stmt = stmt.where(Document.total_amount <= filters.amount_to)
        if filters.search:
            term = f"%{filters.search}%"
            stmt = stmt.where(
                or_(
                    Document.number.ilike(term),
                    Document.comment.ilike(term),
                    Document.counterparty_name.ilike(term),
                )
            )

        total = int(self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        docs = (
            self.db.execute(
                stmt.order_by(Document.date.desc(), Document.number.desc())
                .offset((filters.page - 1) * filters.page_size)
                .limit(filters.page_size)
            )
            .scalars()
            .all()
        )

        items = [to_document_summary(document) for document in docs]
        unpaid_total = sum(
            float(document.total_amount)
            for document in docs
            if document.status in {DocStatus.unpaid, DocStatus.partially_paid}
        )
        return DocumentListResult(items=items, total=total, unpaid_total=unpaid_total)

    def _get_document_local(self, *, doc_id: str, allowed_org_ids: list[str]) -> DocumentDetails | None:
        stmt = (
            select(Document)
            .options(joinedload(Document.lines), joinedload(Document.contract))
            .where(Document.id == doc_id)
            .where(Document.organization_id.in_(allowed_org_ids))
        )
        document = self.db.execute(stmt).scalar_one_or_none()
        if document is None:
            return None
        return to_document_details(document)

    def _render_pdf_local(
        self,
        *,
        doc_id: str,
        allowed_org_ids: list[str],
        form: str,
    ) -> tuple[bytes, str] | None:
        stmt = (
            select(Document)
            .options(joinedload(Document.lines), joinedload(Document.contract))
            .where(Document.id == doc_id)
            .where(Document.organization_id.in_(allowed_org_ids))
        )
        document = self.db.execute(stmt).scalar_one_or_none()
        if document is None:
            return None

        details = to_document_details(document)
        pdf = self._build_document_pdf(details=details, form=form)
        return pdf, f"{document.number}-{form}.pdf"

    def _build_document_pdf(self, *, details: DocumentDetails, form: str) -> bytes:
        vat_total = details.vat_total
        if vat_total is None:
            vat_total = sum((line.vat_amount or 0.0) for line in details.lines)

        report_lines = [
            "DealerTile LK",
            f"Form: {form}",
            f"Document: {details.number} from {details.date.isoformat()}",
            f"Counterparty: {details.counterparty_name}",
            f"Amount: {self._format_decimal(details.total_amount)} {details.currency}",
        ]
        for line in sorted(details.lines, key=lambda item: item.line_no)[:35]:
            unit_value = f" {line.unit}" if line.unit else ""
            report_lines.append(
                " ".join(
                    [
                        f"{line.line_no}.",
                        line.item_name,
                        f"| qty {self._format_decimal(line.quantity)}{unit_value}",
                        f"| amount {self._format_decimal(line.line_amount)}",
                    ]
                )
            )

        if len(details.lines) > 35:
            report_lines.append(f"... more lines: {len(details.lines) - 35}")

        report_lines.append(f"VAT total: {self._format_decimal(vat_total)}")
        report_lines.append(f"Total: {self._format_decimal(details.total_amount)} {details.currency}")
        return self._build_pdf_from_lines(report_lines)

    def _build_pdf_from_lines(self, lines: list[str]) -> bytes:
        max_visible_lines = 44
        visible = lines[:max_visible_lines]
        if len(lines) > max_visible_lines and visible:
            visible[-1] = f"... more lines: {len(lines) - max_visible_lines + 1}"

        content_parts = ["BT", "/F1 10 Tf", "72 760 Td"]
        for index, line in enumerate(visible):
            if index > 0:
                content_parts.append("0 -14 Td")
            escaped_line = self._pdf_escape(self._ascii_safe_text(line))
            content_parts.append(f"({escaped_line}) Tj")
        content_parts.append("ET")

        content_stream = ("\n".join(content_parts) + "\n").encode("latin-1")
        objects: list[bytes] = [
            b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
            b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
            (
                b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
                b" /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>\nendobj\n"
            ),
            (
                f"4 0 obj<< /Length {len(content_stream)} >>\nstream\n".encode("latin-1")
                + content_stream
                + b"endstream\nendobj\n"
            ),
            b"5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        ]

        payload = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = []
        for obj in objects:
            offsets.append(len(payload))
            payload.extend(obj)

        start_xref = len(payload)
        payload.extend(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
        payload.extend(b"0000000000 65535 f \n")
        for offset in offsets:
            payload.extend(f"{offset:010d} 00000 n \n".encode("latin-1"))

        trailer = (
            f"trailer<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{start_xref}\n"
            "%%EOF\n"
        )
        payload.extend(trailer.encode("latin-1"))
        return bytes(payload)

    def _ascii_safe_text(self, value: str) -> str:
        return value.encode("ascii", errors="replace").decode("ascii")

    def _pdf_escape(self, value: str) -> str:
        return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    def _format_decimal(self, value: float) -> str:
        return f"{value:.2f}".rstrip("0").rstrip(".")

    def _export_document_local(
        self,
        *,
        doc_id: str,
        allowed_org_ids: list[str],
        export_format: str,
    ) -> tuple[bytes, str] | None:
        stmt = (
            select(Document)
            .options(joinedload(Document.lines))
            .where(Document.id == doc_id)
            .where(Document.organization_id.in_(allowed_org_ids))
        )
        document = self.db.execute(stmt).scalar_one_or_none()
        if document is None:
            return None

        if export_format == "csv":
            payload = self._export_csv_from_document(document)
        else:
            payload = self._export_xlsx_from_document(document)

        return payload, f"{document.number}.{export_format}"

    def _export_csv_from_document(self, document: Document) -> bytes:
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Line", "Item", "Qty", "Unit", "Price", "Amount", "VAT Rate", "VAT Amount"])
        for line in sorted(document.lines, key=lambda item: item.line_no):
            writer.writerow(
                [
                    line.line_no,
                    line.item_name,
                    line.quantity,
                    line.unit or "",
                    float(line.unit_price),
                    float(line.line_amount),
                    line.vat_rate or "",
                    float(line.vat_amount) if line.vat_amount is not None else "",
                ]
            )
        vat_total = sum(float(line.vat_amount) for line in document.lines if line.vat_amount is not None)
        writer.writerow([])
        writer.writerow(["TOTAL", "", "", "", "", float(document.total_amount), "", vat_total])
        return output.getvalue().encode("utf-8")

    def _export_xlsx_from_document(self, document: Document) -> bytes:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Document"
        sheet.append(["Line", "Item", "Qty", "Unit", "Price", "Amount", "VAT Rate", "VAT Amount"])
        for line in sorted(document.lines, key=lambda item: item.line_no):
            sheet.append(
                [
                    line.line_no,
                    line.item_name,
                    float(line.quantity),
                    line.unit or "",
                    float(line.unit_price),
                    float(line.line_amount),
                    line.vat_rate or "",
                    float(line.vat_amount) if line.vat_amount is not None else "",
                ]
            )
        vat_total = sum(float(line.vat_amount) for line in document.lines if line.vat_amount is not None)
        sheet.append([])
        sheet.append(["TOTAL", "", "", "", "", float(document.total_amount), "", vat_total])

        stream = io.BytesIO()
        workbook.save(stream)
        return stream.getvalue()

    def _export_csv_from_details(self, details: DocumentDetails) -> bytes:
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Line", "Item", "Qty", "Unit", "Price", "Amount", "VAT Rate", "VAT Amount"])
        for line in sorted(details.lines, key=lambda item: item.line_no):
            writer.writerow(
                [
                    line.line_no,
                    line.item_name,
                    line.quantity,
                    line.unit or "",
                    line.unit_price,
                    line.line_amount,
                    line.vat_rate or "",
                    line.vat_amount if line.vat_amount is not None else "",
                ]
            )
        vat_total = details.vat_total
        if vat_total is None:
            vat_total = sum((line.vat_amount or 0.0) for line in details.lines)
        writer.writerow([])
        writer.writerow(["TOTAL", "", "", "", "", details.total_amount, "", vat_total])
        return output.getvalue().encode("utf-8")

    def _export_xlsx_from_details(self, details: DocumentDetails) -> bytes:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Document"
        sheet.append(["Line", "Item", "Qty", "Unit", "Price", "Amount", "VAT Rate", "VAT Amount"])
        for line in sorted(details.lines, key=lambda item: item.line_no):
            sheet.append(
                [
                    line.line_no,
                    line.item_name,
                    line.quantity,
                    line.unit or "",
                    line.unit_price,
                    line.line_amount,
                    line.vat_rate or "",
                    line.vat_amount if line.vat_amount is not None else "",
                ]
            )
        vat_total = details.vat_total
        if vat_total is None:
            vat_total = sum((line.vat_amount or 0.0) for line in details.lines)
        sheet.append([])
        sheet.append(["TOTAL", "", "", "", "", details.total_amount, "", vat_total])

        stream = io.BytesIO()
        workbook.save(stream)
        return stream.getvalue()

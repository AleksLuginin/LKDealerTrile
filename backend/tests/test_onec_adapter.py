from __future__ import annotations

import base64

import httpx
import pytest

from app.core.config import settings
from app.models import DocType
from app.onec.adapter import OneCAdapter, OneCIntegrationError
from app.schemas import DocumentLineOut

DOC_GUID = "fb1410c3-fd1c-11f0-83ae-bc2411d7b619"
COUNTERPARTY_GUID = "11111111-2222-3333-4444-555555555555"


def _sample_row(doc_guid: str, counterparty_guid: str) -> dict[str, object]:
    return {
        "Ref_Key": doc_guid,
        "Date": "2026-02-01T00:00:00+00:00",
        "Number": "INV-100",
        "TotalAmount": 1200.5,
        "Posted": True,
        "Counterparty_Key": counterparty_guid,
        "Counterparty": "Test Counterparty",
        "Contract": "CN-77",
        "Comment": "sample",
    }


def test_odata_get_by_guid_uses_collection_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    seen: dict[str, object] = {}

    def fake_request(method: str, path: str, params: dict | None = None) -> httpx.Response:
        seen["method"] = method
        seen["path"] = path
        seen["params"] = params or {}
        return httpx.Response(status_code=200, json={"value": [{"Ref_Key": DOC_GUID}]})

    monkeypatch.setattr(adapter, "_request_odata", fake_request)

    row = adapter._odata_get_by_guid(entity="Document_Test", guid=DOC_GUID)

    assert row == {"Ref_Key": DOC_GUID}
    assert seen["method"] == "GET"
    assert seen["path"] == "/Document_Test"
    assert seen["params"] == {
        "$format": "json",
        "$top": 1,
        "$filter": f"Ref_Key eq guid'{DOC_GUID}'",
    }


def test_get_document_odata_skips_entity_probe_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]

    monkeypatch.setattr(adapter, "_odata_counterparty_keys", lambda inn: [COUNTERPARTY_GUID])
    monkeypatch.setattr(
        adapter,
        "_odata_entities",
        lambda: {DocType.invoice: "BrokenEntity", DocType.expense: "ExpenseEntity"},
    )

    def fake_get_by_guid(*, entity: str, guid: str) -> dict[str, object] | None:
        if entity == "BrokenEntity":
            raise OneCIntegrationError("entity not available")
        return _sample_row(guid, COUNTERPARTY_GUID)

    monkeypatch.setattr(adapter, "_odata_get_by_guid", fake_get_by_guid)
    monkeypatch.setattr(adapter, "_odata_lines", lambda *, entity, guid, row=None: [])

    details = adapter._get_document_odata(client_inn="7701234567", doc_id=DOC_GUID)

    assert details is not None
    assert details.id == DOC_GUID
    assert details.type == DocType.expense


def test_get_document_odata_returns_header_when_lines_query_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]

    monkeypatch.setattr(adapter, "_odata_counterparty_keys", lambda inn: [COUNTERPARTY_GUID])
    monkeypatch.setattr(adapter, "_odata_entities", lambda: {DocType.invoice: "InvoiceEntity"})
    monkeypatch.setattr(
        adapter,
        "_odata_get_by_guid",
        lambda *, entity, guid: _sample_row(guid, COUNTERPARTY_GUID),
    )

    def fail_lines(*, entity: str, guid: str, row=None):  # noqa: ANN202
        raise OneCIntegrationError("tabular section unavailable")

    monkeypatch.setattr(adapter, "_odata_lines", fail_lines)

    details = adapter._get_document_odata(client_inn="7701234567", doc_id=DOC_GUID)

    assert details is not None
    assert details.id == DOC_GUID
    assert details.lines == []


def test_get_document_odata_raises_when_all_entities_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]

    monkeypatch.setattr(adapter, "_odata_counterparty_keys", lambda inn: [COUNTERPARTY_GUID])
    monkeypatch.setattr(
        adapter,
        "_odata_entities",
        lambda: {DocType.invoice: "InvoiceEntity", DocType.expense: "ExpenseEntity"},
    )

    def fail_probe(*, entity: str, guid: str):  # noqa: ANN202
        raise OneCIntegrationError(f"{entity} failed")

    monkeypatch.setattr(adapter, "_odata_get_by_guid", fail_probe)
    monkeypatch.setattr(adapter, "_get_document_odata_by_scan", lambda **kwargs: None)

    with pytest.raises(OneCIntegrationError, match="details lookup failed"):
        adapter._get_document_odata(client_inn="7701234567", doc_id=DOC_GUID)


def test_get_document_odata_uses_scan_fallback_when_probes_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]

    monkeypatch.setattr(adapter, "_odata_counterparty_keys", lambda inn: [COUNTERPARTY_GUID])
    monkeypatch.setattr(adapter, "_odata_entities", lambda: {DocType.invoice: "InvoiceEntity"})
    monkeypatch.setattr(
        adapter,
        "_odata_get_by_guid",
        lambda **kwargs: (_ for _ in ()).throw(OneCIntegrationError("probe failed")),
    )
    monkeypatch.setattr(
        adapter,
        "_get_document_odata_by_scan",
        lambda **kwargs: adapter._odata_to_details(
            row=_sample_row(DOC_GUID, COUNTERPARTY_GUID),
            doc_type=DocType.invoice,
            lines=[],
        ),
    )

    details = adapter._get_document_odata(client_inn="7701234567", doc_id=DOC_GUID)

    assert details is not None
    assert details.id == DOC_GUID
    assert details.type == DocType.invoice


def test_get_document_odata_prefers_requested_doc_type(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    order: list[str] = []

    monkeypatch.setattr(adapter, "_odata_counterparty_keys", lambda inn: [COUNTERPARTY_GUID])
    monkeypatch.setattr(
        adapter,
        "_odata_entities",
        lambda: {DocType.invoice: "InvoiceEntity", DocType.expense: "ExpenseEntity"},
    )

    def fake_get_by_guid(*, entity: str, guid: str) -> dict[str, object] | None:
        order.append(entity)
        if entity == "ExpenseEntity":
            return _sample_row(guid, COUNTERPARTY_GUID)
        return None

    monkeypatch.setattr(adapter, "_odata_get_by_guid", fake_get_by_guid)
    monkeypatch.setattr(adapter, "_odata_lines", lambda **kwargs: [])

    details = adapter._get_document_odata(
        client_inn="7701234567",
        doc_id=DOC_GUID,
        preferred_doc_type=DocType.expense,
    )

    assert details is not None
    assert order[0] == "ExpenseEntity"


def test_resolve_counterparty_name_by_key(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    seen: dict[str, object] = {}

    def fake_request(method: str, path: str, params: dict | None = None) -> httpx.Response:
        seen["method"] = method
        seen["path"] = path
        seen["params"] = params or {}
        return httpx.Response(status_code=200, json={"value": [{"Description": "ООО Альфа"}]})

    monkeypatch.setattr(adapter, "_request_odata", fake_request)

    resolved = adapter._resolve_counterparty_name_by_key(COUNTERPARTY_GUID)

    assert resolved == "ООО Альфа"
    assert seen["method"] == "GET"
    assert seen["path"] == f"/{settings.onec_odata_counterparty_entity}"
    assert seen["params"] == {
        "$format": "json",
        "$top": 1,
        "$filter": f"{settings.onec_odata_counterparty_key_field} eq guid'{COUNTERPARTY_GUID}'",
    }


def test_row_references_guid_detects_nested_owner() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    row = {"Owner": {"Ref_Key": DOC_GUID}, "Quantity": 1}

    assert adapter._row_references_guid(row, DOC_GUID) is True
    assert adapter._row_references_guid(row, "00000000-0000-0000-0000-000000000000") is False


def test_normalize_guid_extracts_from_uri_string() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    uri = f"http://example.local/odata/standard.odata/Document_Test(guid'{DOC_GUID}')"

    assert adapter._normalize_guid(uri) == DOC_GUID


def test_extract_nested_odata_items_from_results_container() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    payload = {"results": [{"LineNumber": 1}, {"LineNumber": 2}]}

    items = adapter._extract_nested_odata_items(payload)

    assert len(items) == 2


def test_odata_metadata_sections_reads_navigation_properties(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    metadata_xml = """<?xml version="1.0" encoding="utf-8"?>
<edmx:Edmx xmlns:edmx="http://schemas.microsoft.com/ado/2007/06/edmx">
  <edmx:DataServices>
    <Schema xmlns="http://schemas.microsoft.com/ado/2008/09/edm" Namespace="StandardODATA">
      <EntityType Name="Document_ЗаказПокупателя">
        <NavigationProperty Name="Запасы" />
        <NavigationProperty Name="Контрагент" />
      </EntityType>
      <EntityContainer Name="Data">
        <EntitySet Name="Document_ЗаказПокупателя" EntityType="StandardODATA.Document_ЗаказПокупателя" />
      </EntityContainer>
    </Schema>
  </edmx:DataServices>
</edmx:Edmx>
"""

    monkeypatch.setattr(
        adapter,
        "_request_odata",
        lambda method, path, params=None: httpx.Response(status_code=200, text=metadata_xml),
    )

    sections = adapter._odata_metadata_sections("Document_ЗаказПокупателя")

    assert sections == ["Запасы", "Контрагент"]


def test_odata_table_part_entities_prefers_document_table_sets(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    monkeypatch.setattr(
        adapter,
        "_odata_entity_set_names_from_metadata",
        lambda: [
            "Catalog_Контрагенты",
            "Document_ЗаказПокупателя",
            "Document_ЗаказПокупателя_Запасы",
            "Document_ЗаказПокупателя_Услуги",
            "Document_СчетФактура_Товары",
        ],
    )
    row = {"Запасы": {"__deferred": {"uri": "/Document_ЗаказПокупателя(guid'1')/Запасы"}}}

    entities = adapter._odata_table_part_entities(entity="Document_ЗаказПокупателя", row=row)

    assert "Document_ЗаказПокупателя_Запасы" in entities
    assert "Document_ЗаказПокупателя_Услуги" in entities
    assert "Document_ЗаказПокупателя" not in entities


def test_odata_read_table_part_rows_caches_owner_field(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    calls: list[str] = []
    table_entity = "Document_Test_Товары_cache_probe"

    def fake_request(  # noqa: ANN202
        method: str,
        path: str,
        params: dict | None = None,
        timeout_seconds: float | None = None,
    ):
        assert method == "GET"
        assert path == f"/{table_entity}"
        assert timeout_seconds is not None

        filter_expr = str((params or {}).get("$filter", ""))
        owner_field = filter_expr.split(" eq ", maxsplit=1)[0]
        calls.append(owner_field)

        if owner_field == "Recorder_Key":
            return httpx.Response(status_code=200, json={"value": [{"LineNumber": 1, "Quantity": 1}]})
        return httpx.Response(status_code=200, json={"value": []})

    monkeypatch.setattr(adapter, "_request_odata", fake_request)

    first_rows, _ = adapter._odata_read_table_part_rows(table_entity=table_entity, guid=DOC_GUID)
    second_rows, _ = adapter._odata_read_table_part_rows(table_entity=table_entity, guid=DOC_GUID)

    assert first_rows
    assert second_rows
    assert calls[:2] == ["Ref_Key", "Recorder_Key"]
    assert calls[2:3] == ["Recorder_Key"]


def test_hydrate_line_item_names_resolves_guid_from_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    item_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    calls: list[tuple[str, str]] = []

    monkeypatch.setattr(adapter, "_odata_entity_set_names_from_metadata", lambda: ["Catalog_Номенклатура"])

    def fake_request(  # noqa: ANN202
        method: str,
        path: str,
        params: dict | None = None,
        timeout_seconds: float | None = None,
    ):
        calls.append((method, path))
        assert timeout_seconds is not None
        assert path == "/Catalog_Номенклатура"
        assert params is not None
        assert item_guid in str(params.get("$filter", ""))
        return httpx.Response(
            status_code=200,
            json={"value": [{"Ref_Key": item_guid, "Description": "Тестовая позиция"}]},
        )

    monkeypatch.setattr(adapter, "_request_odata", fake_request)

    lines = [
        DocumentLineOut(
            lineNo=1,
            itemCode=item_guid,
            itemName=item_guid,
            quantity=2,
            unit="шт",
            unitPrice=10,
            lineAmount=20,
        )
    ]

    resolved_lines = adapter._hydrate_line_item_names(lines)

    assert resolved_lines[0].item_name == "Тестовая позиция"
    assert calls == [("GET", "/Catalog_Номенклатура")]


def test_hydrate_line_item_names_resolves_when_guid_is_in_item_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    item_guid = "ffffffff-1111-2222-3333-aaaaaaaaaaaa"

    monkeypatch.setattr(adapter, "_odata_entity_set_names_from_metadata", lambda: ["Catalog_Номенклатура"])
    monkeypatch.setattr(
        adapter,
        "_request_odata",
        lambda method, path, params=None, timeout_seconds=None: httpx.Response(
            status_code=200,
            json={"value": [{"Ref_Key": item_guid, "Description": "Позиция из каталога"}]},
        ),
    )

    lines = [
        DocumentLineOut(
            lineNo=1,
            itemCode=None,
            itemName=item_guid,
            quantity=2,
            unit="шт",
            unitPrice=10,
            lineAmount=20,
        )
    ]

    resolved_lines = adapter._hydrate_line_item_names(lines)

    assert resolved_lines[0].item_name == "Позиция из каталога"
    assert resolved_lines[0].item_code == item_guid


def test_resolve_item_names_by_key_retries_without_select_on_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    item_guid = "12345678-9abc-def0-1234-56789abcdef0"
    seen_params: list[dict[str, object]] = []

    monkeypatch.setattr(adapter, "_odata_nomenclature_entities", lambda: ["Catalog_Номенклатура"])

    def fake_request(  # noqa: ANN202
        method: str,
        path: str,
        params: dict | None = None,
        timeout_seconds: float | None = None,
    ):
        assert method == "GET"
        assert path == "/Catalog_Номенклатура"
        assert timeout_seconds is not None
        request_params = dict(params or {})
        seen_params.append(request_params)
        if "$select" in request_params:
            return httpx.Response(status_code=400, json={"error": {"message": "invalid $select"}})
        return httpx.Response(
            status_code=200,
            json={"value": [{"Ref_Key": item_guid, "Description": "Номенклатура из fallback"}]},
        )

    monkeypatch.setattr(adapter, "_request_odata", fake_request)

    resolved = adapter._resolve_item_names_by_key({item_guid})

    assert resolved == {item_guid: "Номенклатура из fallback"}
    assert len(seen_params) == 2
    assert "$select" in seen_params[0]
    assert "$select" not in seen_params[1]


def test_render_pdf_forwards_preferred_doc_type_in_odata_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    seen: dict[str, object] = {}

    monkeypatch.setattr(settings, "onec_integration_mode", "odata")

    def fake_render_pdf_odata(  # noqa: ANN202
        *,
        client_inn: str,
        doc_id: str,
        form: str,
        preferred_doc_type: DocType | None = None,
    ):
        seen["client_inn"] = client_inn
        seen["doc_id"] = doc_id
        seen["form"] = form
        seen["preferred_doc_type"] = preferred_doc_type
        return b"%PDF-1.1", "file.pdf"

    monkeypatch.setattr(adapter, "_render_pdf_odata", fake_render_pdf_odata)

    payload = adapter.render_pdf(
        client_inn="7701234567",
        doc_id=DOC_GUID,
        allowed_org_ids=[],
        form="invoice",
        preferred_doc_type=DocType.invoice,
    )

    assert payload == (b"%PDF-1.1", "file.pdf")
    assert seen == {
        "client_inn": "7701234567",
        "doc_id": DOC_GUID,
        "form": "invoice",
        "preferred_doc_type": DocType.invoice,
    }


def test_export_document_forwards_preferred_doc_type_in_odata_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    seen: dict[str, object] = {}

    monkeypatch.setattr(settings, "onec_integration_mode", "odata")

    def fake_export_document_odata(  # noqa: ANN202
        *,
        client_inn: str,
        doc_id: str,
        export_format: str,
        preferred_doc_type: DocType | None = None,
    ):
        seen["client_inn"] = client_inn
        seen["doc_id"] = doc_id
        seen["export_format"] = export_format
        seen["preferred_doc_type"] = preferred_doc_type
        return b"csv", "file.csv"

    monkeypatch.setattr(adapter, "_export_document_odata", fake_export_document_odata)

    payload = adapter.export_document(
        client_inn="7701234567",
        doc_id=DOC_GUID,
        allowed_org_ids=[],
        export_format="csv",
        preferred_doc_type=DocType.expense,
    )

    assert payload == (b"csv", "file.csv")
    assert seen == {
        "client_inn": "7701234567",
        "doc_id": DOC_GUID,
        "export_format": "csv",
        "preferred_doc_type": DocType.expense,
    }


def test_render_pdf_odata_uses_ready_pdf_from_odata(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    details = adapter._odata_to_details(
        row=_sample_row(DOC_GUID, COUNTERPARTY_GUID),
        doc_type=DocType.invoice,
        lines=[],
    )
    assert details is not None

    monkeypatch.setattr(adapter, "_get_document_odata", lambda **kwargs: details)
    monkeypatch.setattr(adapter, "_odata_entities", lambda: {DocType.invoice: "Document_ЗаказПокупателя"})
    monkeypatch.setattr(adapter, "_fetch_pdf_from_odata_print", lambda **kwargs: b"%PDF-1.7\nready")

    payload = adapter._render_pdf_odata(
        client_inn="7701234567",
        doc_id=DOC_GUID,
        form="invoice",
        preferred_doc_type=DocType.invoice,
    )

    assert payload == (b"%PDF-1.7\nready", f"{details.number}-invoice.pdf")


def test_render_pdf_odata_raises_when_ready_pdf_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    details = adapter._odata_to_details(
        row=_sample_row(DOC_GUID, COUNTERPARTY_GUID),
        doc_type=DocType.invoice,
        lines=[],
    )
    assert details is not None

    monkeypatch.setattr(adapter, "_get_document_odata", lambda **kwargs: details)
    monkeypatch.setattr(adapter, "_odata_entities", lambda: {DocType.invoice: "Document_ЗаказПокупателя"})
    monkeypatch.setattr(adapter, "_fetch_pdf_from_odata_print", lambda **kwargs: None)
    monkeypatch.setattr(settings, "onec_gateway_base_url", None)
    monkeypatch.setattr(settings, "onec_api_base_url", None)
    monkeypatch.setattr(settings, "onec_odata_base_url", None)

    with pytest.raises(OneCIntegrationError, match="print form is unavailable"):
        adapter._render_pdf_odata(
            client_inn="7701234567",
            doc_id=DOC_GUID,
            form="invoice",
            preferred_doc_type=DocType.invoice,
        )


def test_render_pdf_odata_falls_back_to_remote_print_when_odata_print_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    details = adapter._odata_to_details(
        row=_sample_row(DOC_GUID, COUNTERPARTY_GUID),
        doc_type=DocType.invoice,
        lines=[],
    )
    assert details is not None
    seen: dict[str, object] = {}

    monkeypatch.setattr(adapter, "_get_document_odata", lambda **kwargs: details)
    monkeypatch.setattr(adapter, "_odata_entities", lambda: {DocType.invoice: "Document_ЗаказПокупателя"})
    monkeypatch.setattr(
        adapter,
        "_fetch_pdf_from_odata_print",
        lambda **kwargs: (_ for _ in ()).throw(OneCIntegrationError("path segment not found")),
    )
    monkeypatch.setattr(settings, "onec_gateway_base_url", "http://gateway.local/lk/v1")
    monkeypatch.setattr(settings, "onec_api_base_url", "http://api.local/lk/v1")

    def fake_render_pdf_remote(  # noqa: ANN202
        *,
        client_inn: str,
        doc_id: str,
        form: str,
        preferred_doc_type: DocType | None = None,
        base_url: str | None = None,
    ):
        seen["client_inn"] = client_inn
        seen["doc_id"] = doc_id
        seen["form"] = form
        seen["preferred_doc_type"] = preferred_doc_type
        seen["base_url"] = base_url
        return b"%PDF-1.7\nvariant", "variant.pdf"

    monkeypatch.setattr(adapter, "_render_pdf_remote", fake_render_pdf_remote)

    payload = adapter._render_pdf_odata(
        client_inn="7701234567",
        doc_id=DOC_GUID,
        form="invoice",
        preferred_doc_type=None,
    )

    assert payload == (b"%PDF-1.7\nvariant", "variant.pdf")
    assert seen == {
        "client_inn": "7701234567",
        "doc_id": DOC_GUID,
        "form": "invoice",
        "preferred_doc_type": DocType.invoice,
        "base_url": "http://gateway.local/lk/v1",
    }


def test_render_pdf_remote_retries_without_type_and_returns_pdf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    seen_params: list[dict[str, str]] = []
    seen_accept: list[str] = []

    def fake_request_remote(  # noqa: ANN202
        *,
        method: str,
        path: str,
        params: dict | None = None,
        base_url: str | None = None,
        accept: str = "application/json",
    ):
        assert method == "GET"
        assert path == f"/docs/{DOC_GUID}/print"
        assert base_url == "http://api.local/lk/v1"
        request_params = dict(params or {})
        seen_params.append(request_params)
        seen_accept.append(accept)
        if "type" in request_params:
            return httpx.Response(status_code=502, text="unknown query parameter type")
        return httpx.Response(
            status_code=200,
            content=b"%PDF-1.4\nok",
            headers={"content-disposition": 'attachment; filename="print.pdf"'},
        )

    monkeypatch.setattr(adapter, "_request_remote", fake_request_remote)

    payload = adapter._render_pdf_remote(
        client_inn="7701234567",
        doc_id=DOC_GUID,
        form="invoice",
        preferred_doc_type=DocType.invoice,
        base_url="http://api.local/lk/v1",
    )

    assert payload == (b"%PDF-1.4\nok", "print.pdf")
    assert seen_params == [
        {"inn": "7701234567", "form": "invoice", "type": "invoice"},
        {"inn": "7701234567", "form": "invoice"},
    ]
    assert all(
        value == "application/pdf,application/octet-stream,application/json"
        for value in seen_accept
    )


def test_render_pdf_remote_raises_with_strategy_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]

    def fake_request_remote(  # noqa: ANN202
        *,
        method: str,
        path: str,
        params: dict | None = None,
        base_url: str | None = None,
        accept: str = "application/json",
    ):
        request_params = dict(params or {})
        if "type" in request_params:
            return httpx.Response(status_code=502, text="bad type")
        if "docType" in request_params:
            return httpx.Response(status_code=500, text="unknown docType")
        return httpx.Response(status_code=503, text="service unavailable")

    monkeypatch.setattr(adapter, "_request_remote", fake_request_remote)

    with pytest.raises(OneCIntegrationError) as exc_info:
        adapter._render_pdf_remote(
            client_inn="7701234567",
            doc_id=DOC_GUID,
            form="invoice",
            preferred_doc_type=DocType.invoice,
            base_url="http://api.local/lk/v1",
        )

    error_text = str(exc_info.value)
    assert "type:502" in error_text
    assert "base:503" in error_text
    assert "docType:500" in error_text


def test_render_pdf_odata_tries_api_base_when_gateway_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    details = adapter._odata_to_details(
        row=_sample_row(DOC_GUID, COUNTERPARTY_GUID),
        doc_type=DocType.invoice,
        lines=[],
    )
    assert details is not None
    seen_bases: list[str | None] = []

    monkeypatch.setattr(adapter, "_get_document_odata", lambda **kwargs: details)
    monkeypatch.setattr(adapter, "_odata_entities", lambda: {DocType.invoice: "Document_ЗаказПокупателя"})
    monkeypatch.setattr(adapter, "_fetch_pdf_from_odata_print", lambda **kwargs: None)
    monkeypatch.setattr(settings, "onec_gateway_base_url", "http://gateway.local/lk/v1")
    monkeypatch.setattr(settings, "onec_api_base_url", "http://api.local/lk/v1")

    def fake_render_pdf_remote(  # noqa: ANN202
        *,
        client_inn: str,
        doc_id: str,
        form: str,
        preferred_doc_type: DocType | None = None,
        base_url: str | None = None,
    ):
        seen_bases.append(base_url)
        if base_url == "http://gateway.local/lk/v1":
            raise OneCIntegrationError("1C print request failed with status 502")
        return b"%PDF-1.7\napi", "api.pdf"

    monkeypatch.setattr(adapter, "_render_pdf_remote", fake_render_pdf_remote)

    payload = adapter._render_pdf_odata(
        client_inn="7701234567",
        doc_id=DOC_GUID,
        form="invoice",
        preferred_doc_type=None,
    )

    assert payload == (b"%PDF-1.7\napi", "api.pdf")
    assert seen_bases == ["http://gateway.local/lk/v1", "http://api.local/lk/v1"]


def test_odata_remote_print_base_urls_dedupes_and_keeps_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]

    monkeypatch.setattr(settings, "onec_gateway_base_url", "http://gateway.local/lk/v1/")
    monkeypatch.setattr(settings, "onec_api_base_url", "http://gateway.local/lk/v1")
    monkeypatch.setattr(settings, "onec_odata_base_url", None)

    base_urls = adapter._odata_remote_print_base_urls()

    assert base_urls == ["http://gateway.local/lk/v1"]


def test_derive_remote_base_urls_from_odata_supports_locale_and_plain_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]

    monkeypatch.setattr(
        settings,
        "onec_odata_base_url",
        "http://94.198.55.161:11300/UNF2025/ru/odata/standard.odata",
    )

    base_urls = adapter._derive_remote_base_urls_from_odata()

    assert base_urls == [
        "http://94.198.55.161:11300/UNF2025/ru/hs/lk/v1",
        "http://94.198.55.161:11300/UNF2025/hs/lk/v1",
    ]


def test_extract_cash_balance_from_row_prefers_money_balance_markers() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    row = {
        "Касса_Key": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "КоличествоОстаток": 999,  # noise: quantity-like field should not win for cash balance
        "СуммаКонечныйОстаток": 15432.75,
    }

    balance = adapter._extract_cash_balance_from_row(row)

    assert balance == 15432.75


def test_extract_cash_balance_from_row_prefers_explicit_closing_balance() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    row = {
        "Касса_Key": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "СуммаКонечныйОстаток": 9800,
        "Приход": 1000,
        "Расход": 600,
    }

    balance = adapter._extract_cash_balance_from_row(row)

    assert balance == 9800


def test_extract_cash_balance_from_row_uses_scanned_register_fields() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    row = {
        "КассаНаименование": "Основная касса",
        "ДенежныеСредстваОстаток": "8450,25",
    }

    balance = adapter._extract_cash_balance_from_row(row)

    assert balance == 8450.25


def test_extract_cash_balance_from_row_uses_income_expense_fields() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    row = {
        "КассаККМ_Key": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "Приход": 1500,
        "Расход": 300,
    }

    balance = adapter._extract_cash_balance_from_row(row)

    assert balance == 1200


def test_extract_cash_balance_from_row_uses_movement_type_sign() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]

    expense_row = {
        "КассаККМ_Key": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "СуммаДвижения": 700,
        "ВидДвижения": "Расход",
    }
    income_row = {
        "КассаККМ_Key": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "AmountMovement": 950,
        "MovementType": "Income",
    }

    assert adapter._extract_cash_balance_from_row(expense_row) == -700
    assert adapter._extract_cash_balance_from_row(income_row) == 950


def test_cash_totals_from_rows_uses_latest_period_for_explicit_balances() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    cash_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    rows = [
        {
            "Касса_Key": cash_guid,
            "Период": "2026-01-01T00:00:00+00:00",
            "СуммаКонечныйОстаток": 100,
        },
        {
            "Касса_Key": cash_guid,
            "Период": "2026-02-01T00:00:00+00:00",
            "СуммаКонечныйОстаток": 350,
        },
        {
            "Касса_Key": cash_guid,
            "Период": "2026-02-01T00:00:00+00:00",
            "СуммаКонечныйОстаток": 50,
        },
        {
            "Касса_Key": cash_guid,
            "Период": "2026-01-15T00:00:00+00:00",
            "СуммаКонечныйОстаток": 220,
        },
    ]

    by_guid, by_name, stats = adapter._cash_totals_from_rows(rows)

    assert by_name == {}
    assert by_guid[cash_guid] == 400
    assert stats["explicit_rows"] == 4


def test_odata_cash_balance_totals_does_not_double_count_duplicate_entities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    cash_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    row = {
        "Касса_Key": cash_guid,
        "СуммаКонечныйОстаток": 1200,
    }

    monkeypatch.setattr(adapter, "_odata_cash_balance_entities", lambda: ["RegA", "RegB"])
    monkeypatch.setattr(adapter, "_odata_additional_cash_balance_entities", lambda **kwargs: [])
    monkeypatch.setattr(adapter, "_odata_read_entity_rows", lambda **kwargs: [row])

    by_guid, by_name = adapter._odata_cash_balance_totals()

    assert by_name == {}
    assert by_guid[cash_guid] == 1200


def test_odata_cash_balance_totals_prefers_explicit_balance_entity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    cash_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    monkeypatch.setattr(adapter, "_odata_cash_balance_entities", lambda: ["RegMovement", "RegBalance"])
    monkeypatch.setattr(adapter, "_odata_additional_cash_balance_entities", lambda **kwargs: [])

    def fake_rows(**kwargs):  # noqa: ANN202
        if kwargs.get("entity") == "RegMovement":
            return [
                {"Касса_Key": cash_guid, "Приход": 900, "Расход": 100},
                {"Касса_Key": cash_guid, "Приход": 800, "Расход": 200},
            ]
        return [{"Касса_Key": cash_guid, "СуммаКонечныйОстаток": 500}]

    monkeypatch.setattr(adapter, "_odata_read_entity_rows", fake_rows)

    by_guid, by_name = adapter._odata_cash_balance_totals()

    assert by_name == {}
    assert by_guid[cash_guid] == 500


def test_extract_explicit_cash_balance_prefers_closing_over_opening() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    row = {
        "ОстатокНачальныйСумма": 100,
        "ОстатокКонечныйСумма": 450,
    }

    balance = adapter._extract_explicit_cash_balance(row)

    assert balance == 450


def test_list_cash_desks_odata_resolves_guid_name_for_missing_catalog_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    cash_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    monkeypatch.setattr(adapter, "_odata_cash_desk_entities", lambda: [])
    monkeypatch.setattr(adapter, "_odata_cash_balance_totals", lambda: ({cash_guid: 777.0}, {}))
    monkeypatch.setattr(adapter, "_resolve_cash_name_by_guid", lambda guid: "Касса Тест")

    items = adapter._list_cash_desks_odata()

    assert len(items) == 1
    assert items[0].id == cash_guid
    assert items[0].name == "Касса Тест"
    assert items[0].balance == 777.0


def test_resolve_cash_name_by_guid_falls_back_to_balance_registers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    cash_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    monkeypatch.setattr(adapter, "_odata_cash_desk_entities", lambda: ["Catalog_Кассы"])
    monkeypatch.setattr(adapter, "_odata_cash_balance_entities", lambda: ["AccumulationRegister_ДенежныеСредства"])

    def fake_request_odata(  # noqa: ANN202
        method: str,
        path: str,
        params: dict | None = None,
        timeout_seconds: float | None = None,
        accept: str = "application/json",
    ):
        assert method == "GET"
        if path == "/Catalog_Кассы":
            return httpx.Response(status_code=200, json={"value": []})
        raise AssertionError(f"Unexpected OData path: {path}")

    monkeypatch.setattr(adapter, "_request_odata", fake_request_odata)
    monkeypatch.setattr(
        adapter,
        "_odata_read_entity_rows",
        lambda **kwargs: [
            {"Касса_Key": cash_guid, "КассаНаименование": "Касса из регистра"},
        ],
    )

    resolved = adapter._resolve_cash_name_by_guid(cash_guid)

    assert resolved == "Касса из регистра"


def test_extract_cash_reference_name_ignores_technical_odata_name() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    row = {
        "Касса": "StandardODATA.Catalog_БанковскиеСчета",
    }

    extracted = adapter._extract_cash_reference_name(row)

    assert extracted is None


def test_extract_cash_reference_guid_ignores_bank_account_reference() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    bank_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    row = {
        "Касса_Key": bank_guid,
        "Касса": {
            "__metadata": {
                "type": "StandardODATA.Catalog_БанковскиеСчета",
            }
        },
    }

    extracted = adapter._extract_cash_reference_guid(row)

    assert extracted is None


def test_row_matches_cash_desk_by_name_description() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    row = {
        "КассаККМ_Description": "Касса Алексей",
        "СуммаДокумента": 2400,
    }

    assert adapter._row_matches_cash_desk(
        row=row,
        cash_guid=None,
        cash_name_key="касса алексей",
    )


def test_list_cash_desk_documents_odata_filters_by_cash_guid(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    cash_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    other_guid = "11111111-2222-3333-4444-555555555555"
    doc_guid = "12345678-1234-1234-1234-1234567890ab"

    monkeypatch.setattr(adapter, "_odata_cash_document_entities", lambda: ["Document_КассовыйЧек"])
    monkeypatch.setattr(
        adapter,
        "_odata_entity_rows_without_filters",
        lambda **kwargs: [
            {
                "Ref_Key": doc_guid,
                "Date": "2026-02-01T00:00:00+00:00",
                "Number": "KKM-1",
                "СуммаДокумента": 2500,
                "Posted": True,
                "КассаККМ_Key": cash_guid,
            },
            {
                "Ref_Key": "aaaaaaaa-0000-0000-0000-000000000000",
                "Date": "2026-02-02T00:00:00+00:00",
                "Number": "KKM-2",
                "СуммаДокумента": 900,
                "Posted": True,
                "КассаККМ_Key": other_guid,
            },
        ],
    )

    summaries = adapter._list_cash_desk_documents_odata(
        cash_desk_id=cash_guid,
        cash_desk_name=None,
    )

    assert len(summaries) == 1
    assert summaries[0].id == doc_guid


def test_extract_quantity_balance_from_row_uses_quantity_balance_markers() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    row = {
        "НоменклатураНаименование": "Товар 1",
        "ОстатокКоличествоКонечный": "12.5",
    }

    balance = adapter._extract_quantity_balance_from_row(row)

    assert balance == 12.5


def test_extract_pdf_bytes_accepts_base64_json_payload() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    payload = {"data": base64.b64encode(b"%PDF-1.4\nbinary").decode("ascii")}
    response = httpx.Response(status_code=200, json=payload)

    extracted = adapter._extract_pdf_bytes(response)

    assert extracted == b"%PDF-1.4\nbinary"


def test_odata_to_details_resolves_counterparty_name_when_field_is_guid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    row = _sample_row(DOC_GUID, COUNTERPARTY_GUID)
    row["Counterparty"] = {"Ref_Key": COUNTERPARTY_GUID}

    monkeypatch.setattr(
        adapter,
        "_resolve_counterparty_name_by_key",
        lambda key_value: "ООО Контрагент",
    )

    details = adapter._odata_to_details(row=row, doc_type=DocType.invoice, lines=[])

    assert details is not None
    assert details.counterparty_name == "ООО Контрагент"


def test_get_document_odata_by_scan_loads_lines_for_export(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    row = _sample_row(DOC_GUID, COUNTERPARTY_GUID)
    line = DocumentLineOut(
        lineNo=1,
        itemCode="ITEM-1",
        itemName="Тестовая строка",
        quantity=2,
        unit="шт",
        unitPrice=500,
        lineAmount=1000,
        vatRate="20%",
        vatAmount=200,
    )

    monkeypatch.setattr(adapter, "_odata_entities", lambda: {DocType.invoice: "Document_ЗаказПокупателя"})
    monkeypatch.setattr(adapter, "_odata_entity_rows", lambda **kwargs: [row])
    monkeypatch.setattr(adapter, "_odata_lines", lambda **kwargs: [line])

    details = adapter._get_document_odata_by_scan(
        client_inn="7701234567",
        guid=DOC_GUID,
        counterparty_keys=[COUNTERPARTY_GUID],
        preferred_doc_type=DocType.invoice,
    )

    assert details is not None
    assert len(details.lines) == 1
    assert details.lines[0].item_name == "Тестовая строка"


def test_export_csv_from_details_contains_vat_columns_and_total_row() -> None:
    adapter = OneCAdapter(db=None)  # type: ignore[arg-type]
    details = adapter._odata_to_details(
        row={
            "Ref_Key": DOC_GUID,
            "Date": "2026-02-01T00:00:00+00:00",
            "Number": "INV-200",
            "TotalAmount": 1320.0,
            "Posted": True,
            "Counterparty_Key": COUNTERPARTY_GUID,
            "Counterparty": "ООО Тест",
            "VATTotal": None,
        },
        doc_type=DocType.invoice,
        lines=[
            DocumentLineOut(
                lineNo=1,
                itemCode="ITEM-1",
                itemName="Позиция 1",
                quantity=1,
                unit="шт",
                unitPrice=1000,
                lineAmount=1000,
                vatRate="20%",
                vatAmount=200,
            )
        ],
    )
    assert details is not None

    payload = adapter._export_csv_from_details(details).decode("utf-8")
    rows = payload.strip().splitlines()

    assert rows[0] == "Line,Item,Qty,Unit,Price,Amount,VAT Rate,VAT Amount"
    assert "20%" in rows[1]
    assert rows[-1] == "TOTAL,,,,,1320.0,,200.0"

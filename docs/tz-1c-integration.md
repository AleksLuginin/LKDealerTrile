# TZ for 1C Developer: LK Client Cabinet Integration

## 1. Goal
Implement a secure 1C integration layer that serves client documents to an external web cabinet.
Main principles:
- Authentication in web layer: `INN + OTP`.
- Authorization in backend/1C: strict server-side check `INN -> counterparties/contracts -> documents`.
- Print forms are generated in 1C and returned as PDF.

## 2. Base assumptions
- Language/locale: RU data, API payload in JSON.
- Configurations: typical `UNF/UT/ERP/BP` (adapt object names in concrete infobase).
- 1C mode: client-server.
- Recommended integration topology: Variant B (internal gateway near 1C).
- External document id in web API is UUID (not raw 1C link).

## 3. Scope of 1C objects to implement

### 3.1 Common modules
Create server common modules:
- `LK_Api` (Server, Export) - integration entry points.
- `LK_Access` (Server, Export) - INN access model and permission checks.
- `LK_Documents` (Server, Export) - list/detail retrieval with filters.
- `LK_Printing` (Server, Export) - print form generation to PDF.
- `LK_Logging` (Server, Export) - audit/integration logs.
- `LK_Serialization` (Server, Export) - JSON mapping helpers.

### 3.2 HTTP service (if Variant A is used)
Create HTTP service `lk/v1` with methods:
- `POST /auth/introspect` (optional service auth validation)
- `GET /docs`
- `GET /docs/{id}`
- `GET /docs/{id}/print`

If Variant B (gateway) is used, these methods can stay internal (callable from gateway connector).

### 3.3 Registers
Create information register `LK_ApiLogs` (or equivalent) with fields:
- `Moment` (DateTime)
- `Inn` (String 12)
- `Method` (String 100)
- `RequestId` (String 36)
- `Result` (Enum: Success/Error)
- `DocCount` (Number)
- `ErrorText` (String 500)
- `DurationMs` (Number)

Optional:
- Register `LK_InnBindings` for manual overrides if one INN must map to explicit subset of counterparties/contracts.

## 4. Service account and roles
Create role `LK_ServiceReadOnly`:
- Read only required directories: counterparties, contracts, items, units, VAT rates, organizations.
- Read only required documents (list defined below).
- Deny posting/editing/deleting.
- Deny access to unrelated domains (salary, HR, restricted finance sections, etc.).

Use a dedicated integration user with:
- Strong password / token-based auth.
- IP allowlist or VPN-bound access.
- Rotation policy for credentials.

## 5. Published document set
Minimum required:
- Sales invoice (`Schet na oplatu` / equivalent).
- Sales documents (`Realizatsiya tovarov i uslug`) as expense/outgoing.
- Purchase receipt (`Postuplenie tovarov i uslug`) as incoming.
- Waybill (`TORG-12`) / `UPD` / `Act` depending on accounting schema.

Optional:
- VAT invoices (`Schet-faktura`).
- Payments and bank statements.

## 6. Access model: only own documents

### 6.1 Core rule
For every request with `INN`:
1. Find all counterparties with the same INN.
2. Determine allowed contracts for these counterparties.
3. Return only documents where `Counterparty` belongs to allowed set.
4. Optional contract-level narrowing if required by business.

### 6.2 Edge cases
- One INN -> several counterparties: return union by default.
- INN 12 digits (individual) is supported the same way.
- INN not found: return generic access error (`Access is not configured`) without details.

## 7. Internal method contract (1C)

### 7.1 Access functions

```1c
Function LK_GetCounterpartiesByInn(Inn) Export
    // Validate format: 10 or 12 digits
    // Return Array of CounterpartyRef
EndFunction
```

```1c
Function LK_GetAllowedContracts(Counterparties, OptionalFilter = Undefined) Export
    // Return Array of ContractRef (or empty means all contracts of allowed counterparties)
EndFunction
```

```1c
Function LK_CheckDocumentAccess(Inn, DocumentRef) Export
    // Return True if document counterparty (and optional contract) is allowed for INN
EndFunction
```

### 7.2 Document list/details

```1c
Function LK_GetDocuments(Inn, Filters) Export
    // Filters: Type, DateFrom, DateTo, Status, Search, Page, PageSize
    // Return structure:
    // { Items, Total, Summary }
EndFunction
```

```1c
Function LK_GetDocumentDetails(Inn, ExternalId) Export
    // Resolve external UUID -> internal document ref
    // Check access via LK_CheckDocumentAccess
    // Return header + tabular part
EndFunction
```

### 7.3 Print forms

```1c
Function LK_GetDocumentPrintPdf(Inn, ExternalId, PrintFormName) Export
    // Resolve id, check access, build print form and convert to PDF
    // Return BinaryData
EndFunction
```

### 7.4 Logging

```1c
Procedure LK_LogApiCall(Inn, Method, RequestId, Result, DocCount, ErrorText, DurationMs) Export
    // Write to LK_ApiLogs register
EndProcedure
```

## 8. External ID mapping (required)
Avoid exposing raw 1C references in web API.
Use one of the two patterns:

1. `Gateway mapping table` (recommended):
- Gateway stores `externalUuid <-> {docType, internalRef}`.
- 1C receives internal ref from trusted gateway only.

2. `Deterministic UUID from 1C object`:
- Store dedicated UUID in document extension attribute and always return it.
- Reverse lookup by this UUID in dedicated index/search.

## 9. Pseudocode: documents query by INN

```1c
Function LK_GetDocuments(Inn, Filters) Export

    Counterparties = LK_GetCounterpartiesByInn(Inn);
    If Counterparties.Count() = 0 Then
        Raise "Access is not configured";
    EndIf;

    Query = New Query;
    Query.Text =
    "SELECT
    |    Doc.Ref AS Ref,
    |    Doc.Date AS Date,
    |    Doc.Number AS Number,
    |    Doc.TotalAmount AS Amount,
    |    Doc.Currency AS Currency,
    |    Doc.Posted AS Posted,
    |    Doc.Counterparty AS Counterparty,
    |    Doc.Contract AS Contract
    |FROM
    |    Document.SalesInvoice AS Doc
    |WHERE
    |    Doc.Counterparty IN (&Counterparties)
    |    AND Doc.Date >= &DateFrom
    |    AND Doc.Date <= &DateTo";

    Query.SetParameter("Counterparties", Counterparties);
    Query.SetParameter("DateFrom", Filters.DateFrom);
    Query.SetParameter("DateTo", Filters.DateTo);

    // Add status/text filters, pagination and sorting here

    Selection = Query.Execute().Select();
    // Convert to JSON DTO list

    Return Result;

EndFunction
```

## 10. Print form implementation notes
- Keep print generation in 1C to match accounting forms exactly.
- Supported forms per document type are configured explicitly.
- Cache policy can be handled in web/gateway by key:
  `docExternalId + form + documentVersion`.
- If document changed, cached file must be invalidated.

## 11. Security requirements for 1C layer
- Enforce TLS for all external calls.
- Accept requests only from trusted backend/gateway identity.
- Add request rate limits in gateway, not only web API.
- Log denied access attempts.
- Do not leak whether INN exists in base.

## 12. Monitoring and incidents
Implement lightweight health metrics:
- 1C API availability.
- Average latency by method.
- Error rate and top error codes.
- Queue/retry depth in gateway (if used).

Minimal incident payload:
- RequestId
- Timestamp
- Method
- Inn (masked in external logs if needed)
- Error text

## 13. Acceptance criteria for 1C part
- For authorized INN, 1C returns only own documents.
- Access check works even if client tampers with `docId`.
- PDF print forms are returned and match standard 1C forms.
- API calls are logged in `LK_ApiLogs`.
- Service role cannot edit accounting data.

## 14. Delivery plan for 1C developer
1. Create role and service user (`LK_ServiceReadOnly`).
2. Implement modules `LK_Access`, `LK_Documents`, `LK_Printing`, `LK_Logging`.
3. Publish HTTP service or internal connector methods.
4. Implement external UUID mapping.
5. Add logs and health endpoints.
6. Execute functional/security tests on pilot INNs.

## 15. Configuration-specific adaptation checklist
Before development start, confirm:
- Actual configuration (`UNF`, `UT`, `ERP`, `BP`) and version.
- Exact metadata names for target documents.
- Available print forms per document type.
- Where INN is stored in current master data model.
- Deployment mode: on-prem server, private cloud, or VPS with VPN.

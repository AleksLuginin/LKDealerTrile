from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models import AccountStatus, DocStatus, DocType, OtpChannel

Inn = str


class ApiModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class RequestOtpRequest(ApiModel):
    inn: Inn = Field(pattern=r"^\d{10}(\d{2})?$")
    channel: OtpChannel = OtpChannel.email
    captcha_token: str | None = Field(default=None, alias="captchaToken")


class RequestOtpResponse(ApiModel):
    request_id: str = Field(alias="requestId")
    ttl_seconds: int = Field(alias="ttlSeconds")
    resend_after_seconds: int = Field(alias="resendAfterSeconds")
    masked_destination: str | None = Field(default=None, alias="maskedDestination")
    debug_code: str | None = Field(default=None, alias="debugCode")


class VerifyOtpRequest(ApiModel):
    inn: Inn = Field(pattern=r"^\d{10}(\d{2})?$")
    request_id: str = Field(alias="requestId")
    code: str = Field(pattern=r"^\d{4,8}$")


class LoginWithPasswordRequest(ApiModel):
    inn: Inn = Field(pattern=r"^\d{10}(\d{2})?$")
    password: str = Field(min_length=8, max_length=256)


class RefreshRequest(ApiModel):
    refresh_token: str | None = Field(default=None, alias="refreshToken")


class TokenPair(ApiModel):
    access_token: str = Field(alias="accessToken")
    token_type: Literal["Bearer"] = Field(default="Bearer", alias="tokenType")
    expires_in: int = Field(alias="expiresIn")
    refresh_token: str = Field(alias="refreshToken")
    refresh_expires_in: int = Field(alias="refreshExpiresIn")


class OrganizationSummary(ApiModel):
    id: str
    name: str
    inn: str


class ContractSummary(ApiModel):
    id: str
    number: str
    date: date


class MeResponse(ApiModel):
    client_id: str = Field(alias="clientId")
    inn: str
    display_name: str = Field(alias="displayName")
    manager_name: str | None = Field(default=None, alias="managerName")
    manager_email: str | None = Field(default=None, alias="managerEmail")
    manager_phone: str | None = Field(default=None, alias="managerPhone")
    organizations: list[OrganizationSummary]
    contracts: list[ContractSummary]


class DocumentSummary(ApiModel):
    id: str
    date: date
    number: str
    type: DocType
    total_amount: float = Field(alias="totalAmount")
    currency: str
    status: DocStatus
    order_status: str | None = Field(default=None, alias="orderStatus")
    contract_name: str | None = Field(default=None, alias="contractName")
    warehouse_or_object: str | None = Field(default=None, alias="warehouseOrObject")
    comment: str | None = None
    last_changed_at: datetime = Field(alias="lastChangedAt")


class DocumentLineOut(ApiModel):
    line_no: int = Field(alias="lineNo")
    item_code: str | None = Field(default=None, alias="itemCode")
    item_name: str = Field(alias="itemName")
    quantity: float
    unit: str | None = None
    unit_price: float = Field(alias="unitPrice")
    line_amount: float = Field(alias="lineAmount")
    vat_rate: str | None = Field(default=None, alias="vatRate")
    vat_amount: float | None = Field(default=None, alias="vatAmount")


class DocumentDetails(DocumentSummary):
    counterparty_name: str = Field(alias="counterpartyName")
    contract_number: str | None = Field(default=None, alias="contractNumber")
    payment_status: str | None = Field(default=None, alias="paymentStatus")
    vat_total: float | None = Field(default=None, alias="vatTotal")
    lines: list[DocumentLineOut]


class ListSummary(ApiModel):
    unpaid_total: float = Field(alias="unpaidTotal")
    docs_count: int = Field(alias="docsCount")


class DocumentListResponse(ApiModel):
    items: list[DocumentSummary]
    page: int
    page_size: int = Field(alias="pageSize")
    total: int
    summary: ListSummary


class NomenclatureBalanceItem(ApiModel):
    id: str
    name: str
    article: str | None = None
    unit: str | None = None
    stock_balance: float = Field(alias="stockBalance")


class NomenclatureBalanceListResponse(ApiModel):
    items: list[NomenclatureBalanceItem]
    total: int


class CashDeskBalanceItem(ApiModel):
    id: str
    name: str
    currency: str = "RUB"
    balance: float


class CashDeskBalanceListResponse(ApiModel):
    items: list[CashDeskBalanceItem]
    total: int


class CashDeskDocumentsResponse(ApiModel):
    cash_desk_id: str = Field(alias="cashDeskId")
    cash_desk_name: str | None = Field(default=None, alias="cashDeskName")
    items: list[DocumentSummary]
    total: int


class AdminClientUpsertRequest(ApiModel):
    inn: Inn = Field(pattern=r"^\d{10}(\d{2})?$")
    display_name: str | None = Field(default=None, alias="displayName")
    status: AccountStatus
    otp_emails: list[str] = Field(default_factory=list, alias="otpEmails")
    otp_phones: list[str] = Field(default_factory=list, alias="otpPhones")
    organization_ids: list[str] = Field(default_factory=list, alias="organizationIds")
    contract_ids: list[str] = Field(default_factory=list, alias="contractIds")


class AdminClientStatusUpdateRequest(ApiModel):
    status: AccountStatus


class AdminClientOut(ApiModel):
    client_id: str = Field(alias="clientId")
    inn: str
    display_name: str | None = Field(default=None, alias="displayName")
    status: AccountStatus
    otp_emails: list[str] = Field(default_factory=list, alias="otpEmails")
    otp_phones: list[str] = Field(default_factory=list, alias="otpPhones")
    organization_ids: list[str] = Field(default_factory=list, alias="organizationIds")
    contract_ids: list[str] = Field(default_factory=list, alias="contractIds")
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")


class AdminClientListResponse(ApiModel):
    items: list[AdminClientOut]
    page: int
    page_size: int = Field(alias="pageSize")
    total: int


class IntegrationHealthResponse(ApiModel):
    status: Literal["ok", "degraded", "failed"]
    checked_at: datetime = Field(alias="checkedAt")
    one_c: dict[str, Any] = Field(alias="oneC")


class AdminLoginRequest(ApiModel):
    username: str = Field(min_length=3, max_length=128)
    password: str = Field(min_length=8, max_length=256)


class AdminTokenPair(TokenPair):
    roles: list[str]
    permissions: list[str]


class AdminMeResponse(ApiModel):
    user_id: str = Field(alias="userId")
    username: str
    display_name: str | None = Field(default=None, alias="displayName")
    is_active: bool = Field(alias="isActive")
    roles: list[str]
    permissions: list[str]


class RbacPermissionOut(ApiModel):
    id: str
    code: str
    description: str | None = None


class RbacRoleOut(ApiModel):
    id: str
    name: str
    description: str | None = None
    is_system: bool = Field(alias="isSystem")
    permissions: list[RbacPermissionOut]


class RbacRoleCreateRequest(ApiModel):
    name: str = Field(min_length=3, max_length=64)
    description: str | None = Field(default=None, max_length=255)
    permission_codes: list[str] = Field(alias="permissionCodes")


class RbacRoleUpdateRequest(ApiModel):
    description: str | None = Field(default=None, max_length=255)
    permission_codes: list[str] | None = Field(default=None, alias="permissionCodes")


class RbacUserOut(ApiModel):
    id: str
    username: str
    display_name: str | None = Field(default=None, alias="displayName")
    is_active: bool = Field(alias="isActive")
    roles: list[str]
    permissions: list[str]
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")


class RbacUserCreateRequest(ApiModel):
    username: str = Field(min_length=3, max_length=128)
    password: str = Field(min_length=8, max_length=256)
    display_name: str | None = Field(default=None, alias="displayName", max_length=255)
    is_active: bool = Field(default=True, alias="isActive")
    role_ids: list[str] = Field(default_factory=list, alias="roleIds")


class RbacUserUpdateRequest(ApiModel):
    display_name: str | None = Field(default=None, alias="displayName", max_length=255)
    is_active: bool | None = Field(default=None, alias="isActive")
    role_ids: list[str] | None = Field(default=None, alias="roleIds")


class RbacSetPasswordRequest(ApiModel):
    password: str = Field(min_length=8, max_length=256)


class ErrorResponse(ApiModel):
    code: str
    message: str
    request_id: str = Field(alias="requestId")
    details: dict[str, Any] | None = None

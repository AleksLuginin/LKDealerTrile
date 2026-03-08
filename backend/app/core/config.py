from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "DealerTile LK API"
    api_prefix: str = "/api/v1"
    debug: bool = False

    database_url: str = "sqlite:///./lk.db"

    jwt_secret: str = Field(default="change-me", min_length=16)
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 900
    refresh_token_ttl_seconds: int = 60 * 60 * 24 * 30

    admin_access_token_ttl_seconds: int = 1800
    admin_refresh_token_ttl_seconds: int = 60 * 60 * 24 * 30

    otp_ttl_seconds: int = 300
    otp_resend_after_seconds: int = 60
    otp_max_attempts: int = 5
    otp_code_length: int = 6
    otp_debug_return_code: bool = True
    client_default_password: str = "12345678"

    auth_rate_limit_window_seconds: int = 60
    auth_rate_limit_max_requests: int = 5

    bootstrap_demo_data: bool = True
    bootstrap_admin_username: str = "admin"
    bootstrap_admin_password: str = "admin12345"

    onec_integration_mode: Literal["local", "variant_a", "variant_b", "odata"] = "local"
    onec_api_base_url: str | None = None
    onec_gateway_base_url: str | None = None
    onec_service_token: str | None = None
    onec_basic_username: str | None = None
    onec_basic_password: str | None = None
    onec_timeout_seconds: int = 25
    onec_verify_tls: bool = True
    onec_odata_base_url: str | None = None
    onec_odata_counterparty_entity: str = "Catalog_Контрагенты"
    onec_odata_counterparty_inn_field: str = "ИНН"
    onec_odata_counterparty_key_field: str = "Ref_Key"
    onec_odata_document_counterparty_key_field: str = "Контрагент_Key"
    onec_odata_document_number_field: str = "Number"
    onec_odata_document_date_field: str = "Date"
    onec_odata_document_posted_field: str = "Posted"
    onec_odata_document_total_field: str = "СуммаДокумента"
    onec_odata_document_currency_field: str = "Валюта"
    onec_odata_document_counterparty_name_field: str = "Контрагент"
    onec_odata_document_contract_field: str = "Договор"
    onec_odata_document_comment_field: str = "Комментарий"
    onec_odata_entity_invoice: str | None = "Document_СчетНаОплатуПокупателю"
    onec_odata_entity_expense: str | None = "Document_РеализацияТоваровУслуг"
    onec_odata_entity_receipt: str | None = "Document_ПоступлениеТоваровУслуг"
    onec_odata_entity_waybill: str | None = "Document_РасходнаяНакладная"
    onec_odata_entity_act: str | None = "Document_АктВыполненныхРабот"
    onec_odata_entity_upd: str | None = "Document_УПД"
    onec_odata_entity_sf: str | None = "Document_СчетФактураВыданный"
    onec_odata_entity_payment: str | None = "Document_ПоступлениеБезналичныхДенежныхСредств"
    onec_odata_top: int = 200
    onec_odata_max_rows: int = 5000


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

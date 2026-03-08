from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import hash_password
from app.models import (
    AccountStatus,
    AdminPermission,
    AdminRole,
    AdminUser,
    Client,
    Contract,
    DocStatus,
    DocType,
    Document,
    DocumentLine,
    Organization,
)

DEFAULT_PERMISSIONS: list[tuple[str, str]] = [
    ("clients.read", "Read LK clients"),
    ("clients.write", "Create and update LK clients"),
    ("clients.status", "Change LK client status"),
    ("integration.read", "Read integration health"),
    ("rbac.permissions.read", "Read RBAC permissions"),
    ("rbac.roles.read", "Read RBAC roles"),
    ("rbac.roles.write", "Create/update RBAC roles"),
    ("rbac.users.read", "Read RBAC users"),
    ("rbac.users.write", "Create/update RBAC users"),
]


ROLE_PERMISSION_MAP: dict[str, set[str]] = {
    "superadmin": {code for code, _ in DEFAULT_PERMISSIONS},
    "support": {"clients.read", "clients.status", "integration.read"},
}


def _seed_clients_and_documents(db: Session) -> None:
    existing = db.scalar(select(Client.id).limit(1))
    if existing:
        return

    org_a = Organization(name="ООО Альфа", inn="7701234567")
    org_b = Organization(name="ООО Альфа Север", inn="7701234567")
    org_c = Organization(name="ИП Петров", inn="500300200100")

    db.add_all([org_a, org_b, org_c])
    db.flush()

    contract_a1 = Contract(organization_id=org_a.id, number="Д-100/24", date=date(2024, 1, 15))
    contract_b1 = Contract(organization_id=org_b.id, number="Д-220/24", date=date(2024, 4, 5))
    contract_c1 = Contract(organization_id=org_c.id, number="Д-IP-17", date=date(2024, 3, 22))
    db.add_all([contract_a1, contract_b1, contract_c1])
    db.flush()

    client_alfa = Client(
        inn="7701234567",
        display_name="ООО Альфа Группа",
        status=AccountStatus.active,
        otp_email="client@alfa.ru",
        manager_name="Иван Соколов",
        manager_email="manager@dealertile.ru",
        manager_phone="+7 900 000-00-10",
    )
    client_alfa.organizations = [org_a, org_b]
    client_alfa.contracts = [contract_a1, contract_b1]

    client_petrov = Client(
        inn="500300200100",
        display_name="ИП Петров",
        status=AccountStatus.active,
        otp_email="petrov@example.ru",
        manager_name="Ольга Романова",
        manager_email="olga@dealertile.ru",
        manager_phone="+7 900 000-00-11",
    )
    client_petrov.organizations = [org_c]
    client_petrov.contracts = [contract_c1]

    blocked = Client(
        inn="7722334455",
        display_name="ООО Блок",
        status=AccountStatus.blocked,
        otp_email="blocked@example.ru",
    )

    db.add_all([client_alfa, client_petrov, blocked])
    db.flush()

    docs = [
        Document(
            source_ref="1C-SALE-0001",
            type=DocType.invoice,
            number="СЧ-1001",
            date=date(2025, 12, 20),
            total_amount=152340.00,
            currency="RUB",
            status=DocStatus.unpaid,
            organization_id=org_a.id,
            contract_id=contract_a1.id,
            counterparty_name=org_a.name,
            warehouse_or_object="Склад МСК",
            comment="Оплата до 10 дней",
            vat_total=25390.00,
            payment_status="Не оплачен",
            last_changed_at=datetime(2025, 12, 20, 10, 0, tzinfo=UTC),
            version=3,
        ),
        Document(
            source_ref="1C-SALE-0002",
            type=DocType.expense,
            number="РЕА-205",
            date=date(2026, 1, 11),
            total_amount=89700.00,
            currency="RUB",
            status=DocStatus.posted,
            organization_id=org_b.id,
            contract_id=contract_b1.id,
            counterparty_name=org_b.name,
            warehouse_or_object="Объект Север",
            comment="Отгрузка по графику",
            vat_total=14950.00,
            payment_status="Частично оплачен",
            last_changed_at=datetime(2026, 1, 11, 13, 30, tzinfo=UTC),
            version=2,
        ),
        Document(
            source_ref="1C-IN-0001",
            type=DocType.receipt,
            number="ПР-18",
            date=date(2026, 1, 15),
            total_amount=45000.00,
            currency="RUB",
            status=DocStatus.paid,
            organization_id=org_c.id,
            contract_id=contract_c1.id,
            counterparty_name=org_c.name,
            warehouse_or_object="Склад ЮГ",
            comment="Поставка комплектующих",
            vat_total=7500.00,
            payment_status="Оплачен",
            last_changed_at=datetime(2026, 1, 15, 9, 15, tzinfo=UTC),
            version=1,
        ),
    ]

    db.add_all(docs)
    db.flush()

    db.add_all(
        [
            DocumentLine(
                document_id=docs[0].id,
                line_no=1,
                item_code="T-001",
                item_name="Плитка 30x30",
                quantity=120,
                unit="шт",
                unit_price=980,
                line_amount=117600,
                vat_rate="20%",
                vat_amount=19600,
            ),
            DocumentLine(
                document_id=docs[0].id,
                line_no=2,
                item_code="C-002",
                item_name="Клей усиленный",
                quantity=42,
                unit="меш",
                unit_price=830,
                line_amount=34860,
                vat_rate="20%",
                vat_amount=5790,
            ),
            DocumentLine(
                document_id=docs[1].id,
                line_no=1,
                item_code="T-019",
                item_name="Плитка гранит 60x60",
                quantity=55,
                unit="шт",
                unit_price=1630,
                line_amount=89650,
                vat_rate="20%",
                vat_amount=14941,
            ),
            DocumentLine(
                document_id=docs[2].id,
                line_no=1,
                item_code="K-010",
                item_name="Комплект крепежа",
                quantity=300,
                unit="шт",
                unit_price=150,
                line_amount=45000,
                vat_rate="20%",
                vat_amount=7500,
            ),
        ]
    )


def _seed_rbac(db: Session) -> None:
    existing_permissions = {
        row.code: row for row in db.scalars(select(AdminPermission)).all()
    }
    for code, description in DEFAULT_PERMISSIONS:
        if code not in existing_permissions:
            permission = AdminPermission(code=code, description=description)
            db.add(permission)
            existing_permissions[code] = permission

    db.flush()

    roles_by_name = {row.name: row for row in db.scalars(select(AdminRole)).all()}
    for role_name, permission_codes in ROLE_PERMISSION_MAP.items():
        role = roles_by_name.get(role_name)
        if role is None:
            role = AdminRole(
                name=role_name,
                description="System role",
                is_system=True,
            )
            db.add(role)
            roles_by_name[role_name] = role
            db.flush()

        role.permissions = [existing_permissions[code] for code in sorted(permission_codes)]

    superadmin_role = roles_by_name["superadmin"]

    admin_user = db.scalar(select(AdminUser).where(AdminUser.username == settings.bootstrap_admin_username))
    if admin_user is None:
        admin_user = AdminUser(
            username=settings.bootstrap_admin_username,
            password_hash=hash_password(settings.bootstrap_admin_password),
            display_name="System Administrator",
            is_active=True,
        )
        admin_user.roles = [superadmin_role]
        db.add(admin_user)


def seed_if_empty(db: Session) -> None:
    _seed_clients_and_documents(db)
    _seed_rbac(db)
    db.commit()

from __future__ import annotations

from app.models import AdminPermission, AdminRole, AdminUser, Client, Contract, Document
from app.schemas import (
    AdminClientOut,
    AdminMeResponse,
    ContractSummary,
    DocumentDetails,
    DocumentLineOut,
    DocumentSummary,
    MeResponse,
    OrganizationSummary,
    RbacPermissionOut,
    RbacRoleOut,
    RbacUserOut,
)
from app.services.rbac import collect_permissions


def to_me_response(client: Client) -> MeResponse:
    display_name = client.display_name
    if not display_name:
        same_inn_org = next((org.name for org in client.organizations if org.inn == client.inn), None)
        first_org_name = client.organizations[0].name if client.organizations else None
        display_name = same_inn_org or first_org_name or f"Клиент {client.inn}"

    return MeResponse(
        clientId=client.id,
        inn=client.inn,
        displayName=display_name,
        managerName=client.manager_name,
        managerEmail=client.manager_email,
        managerPhone=client.manager_phone,
        organizations=[
            OrganizationSummary(id=org.id, name=org.name, inn=org.inn) for org in client.organizations
        ],
        contracts=[
            ContractSummary(id=contract.id, number=contract.number, date=contract.date)
            for contract in client.contracts
        ],
    )


def _contract_name(contract: Contract | None) -> str | None:
    if contract is None:
        return None
    return f"{contract.number} от {contract.date.isoformat()}"


def to_document_summary(document: Document) -> DocumentSummary:
    return DocumentSummary(
        id=document.id,
        date=document.date,
        number=document.number,
        type=document.type,
        totalAmount=float(document.total_amount),
        currency=document.currency,
        status=document.status,
        orderStatus=document.payment_status,
        contractName=_contract_name(document.contract),
        warehouseOrObject=document.warehouse_or_object,
        comment=document.comment,
        lastChangedAt=document.last_changed_at,
    )


def to_document_details(document: Document) -> DocumentDetails:
    return DocumentDetails(
        **to_document_summary(document).model_dump(by_alias=True),
        counterpartyName=document.counterparty_name,
        contractNumber=document.contract.number if document.contract else None,
        paymentStatus=document.payment_status,
        vatTotal=document.vat_total,
        lines=[
            DocumentLineOut(
                lineNo=line.line_no,
                itemCode=line.item_code,
                itemName=line.item_name,
                quantity=float(line.quantity),
                unit=line.unit,
                unitPrice=float(line.unit_price),
                lineAmount=float(line.line_amount),
                vatRate=line.vat_rate,
                vatAmount=float(line.vat_amount) if line.vat_amount is not None else None,
            )
            for line in sorted(document.lines, key=lambda value: value.line_no)
        ],
    )


def to_admin_client(client: Client) -> AdminClientOut:
    return AdminClientOut(
        clientId=client.id,
        inn=client.inn,
        displayName=client.display_name,
        status=client.status,
        otpEmails=[client.otp_email] if client.otp_email else [],
        otpPhones=[client.otp_phone] if client.otp_phone else [],
        organizationIds=[org.id for org in client.organizations],
        contractIds=[contract.id for contract in client.contracts],
        createdAt=client.created_at,
        updatedAt=client.updated_at,
    )


def to_rbac_permission(permission: AdminPermission) -> RbacPermissionOut:
    return RbacPermissionOut(id=permission.id, code=permission.code, description=permission.description)


def to_rbac_role(role: AdminRole) -> RbacRoleOut:
    permissions = sorted(role.permissions, key=lambda item: item.code)
    return RbacRoleOut(
        id=role.id,
        name=role.name,
        description=role.description,
        isSystem=role.is_system,
        permissions=[to_rbac_permission(permission) for permission in permissions],
    )


def to_rbac_user(user: AdminUser) -> RbacUserOut:
    role_names = sorted(role.name for role in user.roles)
    permission_codes = sorted(collect_permissions(user))
    return RbacUserOut(
        id=user.id,
        username=user.username,
        displayName=user.display_name,
        isActive=user.is_active,
        roles=role_names,
        permissions=permission_codes,
        createdAt=user.created_at,
        updatedAt=user.updated_at,
    )


def to_admin_me(user: AdminUser) -> AdminMeResponse:
    role_names = sorted(role.name for role in user.roles)
    permission_codes = sorted(collect_permissions(user))
    return AdminMeResponse(
        userId=user.id,
        username=user.username,
        displayName=user.display_name,
        isActive=user.is_active,
        roles=role_names,
        permissions=permission_codes,
    )

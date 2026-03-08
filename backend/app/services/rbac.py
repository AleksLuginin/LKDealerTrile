from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import AdminRole, AdminUser


@dataclass(slots=True)
class AdminAuthContext:
    user: AdminUser
    roles: set[str]
    permissions: set[str]


def get_admin_user_with_relations(db: Session, *, user_id: str | None = None, username: str | None = None) -> AdminUser | None:
    if not user_id and not username:
        return None

    stmt = select(AdminUser).options(
        selectinload(AdminUser.roles).selectinload(AdminRole.permissions)
    )
    if user_id:
        stmt = stmt.where(AdminUser.id == user_id)
    else:
        stmt = stmt.where(AdminUser.username == username)

    return db.scalar(stmt.limit(1))


def collect_permissions(user: AdminUser) -> set[str]:
    permissions: set[str] = set()
    for role in user.roles:
        for permission in role.permissions:
            permissions.add(permission.code)
    return permissions


def build_context(user: AdminUser) -> AdminAuthContext:
    role_names = {role.name for role in user.roles}
    permission_codes = collect_permissions(user)
    return AdminAuthContext(user=user, roles=role_names, permissions=permission_codes)

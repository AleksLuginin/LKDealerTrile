from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.security import hash_password
from app.deps import get_db, require_permissions
from app.models import AdminPermission, AdminRole, AdminUser
from app.schemas import (
    RbacPermissionOut,
    RbacRoleCreateRequest,
    RbacRoleOut,
    RbacRoleUpdateRequest,
    RbacSetPasswordRequest,
    RbacUserCreateRequest,
    RbacUserOut,
    RbacUserUpdateRequest,
)
from app.services.rbac import AdminAuthContext
from app.services.serialization import to_rbac_permission, to_rbac_role, to_rbac_user

router = APIRouter(prefix="/admin/rbac", tags=["AdminRBAC"])


def _load_roles(db: Session, role_ids: list[str]) -> list[AdminRole]:
    if not role_ids:
        return []
    return db.scalars(
        select(AdminRole)
        .options(selectinload(AdminRole.permissions))
        .where(AdminRole.id.in_(role_ids))
    ).all()


def _load_permissions_by_codes(db: Session, codes: list[str]) -> list[AdminPermission]:
    if not codes:
        return []
    return db.scalars(select(AdminPermission).where(AdminPermission.code.in_(codes))).all()


@router.get("/permissions", response_model=list[RbacPermissionOut])
def list_permissions(
    _: AdminAuthContext = Depends(require_permissions("rbac.permissions.read")),
    db: Session = Depends(get_db),
) -> list[RbacPermissionOut]:
    rows = db.scalars(select(AdminPermission).order_by(AdminPermission.code.asc())).all()
    return [to_rbac_permission(row) for row in rows]


@router.get("/roles", response_model=list[RbacRoleOut])
def list_roles(
    _: AdminAuthContext = Depends(require_permissions("rbac.roles.read")),
    db: Session = Depends(get_db),
) -> list[RbacRoleOut]:
    rows = db.scalars(
        select(AdminRole)
        .options(selectinload(AdminRole.permissions))
        .order_by(AdminRole.name.asc())
    ).all()
    return [to_rbac_role(row) for row in rows]


@router.post("/roles", response_model=RbacRoleOut, status_code=status.HTTP_201_CREATED)
def create_role(
    payload: RbacRoleCreateRequest,
    _: AdminAuthContext = Depends(require_permissions("rbac.roles.write")),
    db: Session = Depends(get_db),
) -> RbacRoleOut:
    existing = db.scalar(select(AdminRole).where(AdminRole.name == payload.name).limit(1))
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Role already exists")

    permissions = _load_permissions_by_codes(db, payload.permission_codes)
    if len(permissions) != len(set(payload.permission_codes)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown permission code")

    role = AdminRole(name=payload.name, description=payload.description, is_system=False)
    role.permissions = permissions
    db.add(role)
    db.commit()
    db.refresh(role)

    role = db.scalar(
        select(AdminRole)
        .options(selectinload(AdminRole.permissions))
        .where(AdminRole.id == role.id)
    )
    assert role is not None
    return to_rbac_role(role)


@router.patch("/roles/{role_id}", response_model=RbacRoleOut)
def update_role(
    role_id: str,
    payload: RbacRoleUpdateRequest,
    _: AdminAuthContext = Depends(require_permissions("rbac.roles.write")),
    db: Session = Depends(get_db),
) -> RbacRoleOut:
    role = db.scalar(
        select(AdminRole)
        .options(selectinload(AdminRole.permissions))
        .where(AdminRole.id == role_id)
        .limit(1)
    )
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")

    if payload.description is not None:
        role.description = payload.description

    if payload.permission_codes is not None:
        permissions = _load_permissions_by_codes(db, payload.permission_codes)
        if len(permissions) != len(set(payload.permission_codes)):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown permission code")
        role.permissions = permissions

    db.commit()
    db.refresh(role)

    role = db.scalar(
        select(AdminRole)
        .options(selectinload(AdminRole.permissions))
        .where(AdminRole.id == role.id)
    )
    assert role is not None
    return to_rbac_role(role)


@router.get("/users", response_model=list[RbacUserOut])
def list_users(
    page: int = Query(default=1, ge=1),
    pageSize: int = Query(default=50, ge=1, le=100),
    _: AdminAuthContext = Depends(require_permissions("rbac.users.read")),
    db: Session = Depends(get_db),
) -> list[RbacUserOut]:
    rows = db.scalars(
        select(AdminUser)
        .options(selectinload(AdminUser.roles).selectinload(AdminRole.permissions))
        .order_by(AdminUser.created_at.desc())
        .offset((page - 1) * pageSize)
        .limit(pageSize)
    ).all()
    return [to_rbac_user(row) for row in rows]


@router.post("/users", response_model=RbacUserOut, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: RbacUserCreateRequest,
    _: AdminAuthContext = Depends(require_permissions("rbac.users.write")),
    db: Session = Depends(get_db),
) -> RbacUserOut:
    existing = db.scalar(select(AdminUser).where(AdminUser.username == payload.username).limit(1))
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already exists")

    roles = _load_roles(db, payload.role_ids)
    if len(roles) != len(set(payload.role_ids)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown role id")

    user = AdminUser(
        username=payload.username,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name,
        is_active=payload.is_active,
    )
    user.roles = roles
    db.add(user)
    db.commit()
    db.refresh(user)

    user = db.scalar(
        select(AdminUser)
        .options(selectinload(AdminUser.roles).selectinload(AdminRole.permissions))
        .where(AdminUser.id == user.id)
    )
    assert user is not None
    return to_rbac_user(user)


@router.patch("/users/{user_id}", response_model=RbacUserOut)
def update_user(
    user_id: str,
    payload: RbacUserUpdateRequest,
    _: AdminAuthContext = Depends(require_permissions("rbac.users.write")),
    db: Session = Depends(get_db),
) -> RbacUserOut:
    user = db.scalar(
        select(AdminUser)
        .options(selectinload(AdminUser.roles).selectinload(AdminRole.permissions))
        .where(AdminUser.id == user_id)
        .limit(1)
    )
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if payload.display_name is not None:
        user.display_name = payload.display_name
    if payload.is_active is not None:
        user.is_active = payload.is_active
    if payload.role_ids is not None:
        roles = _load_roles(db, payload.role_ids)
        if len(roles) != len(set(payload.role_ids)):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown role id")
        user.roles = roles

    db.commit()
    db.refresh(user)

    user = db.scalar(
        select(AdminUser)
        .options(selectinload(AdminUser.roles).selectinload(AdminRole.permissions))
        .where(AdminUser.id == user.id)
    )
    assert user is not None
    return to_rbac_user(user)


@router.post(
    "/users/{user_id}/password",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def set_user_password(
    user_id: str,
    payload: RbacSetPasswordRequest,
    _: AdminAuthContext = Depends(require_permissions("rbac.users.write")),
    db: Session = Depends(get_db),
) -> Response:
    user = db.scalar(select(AdminUser).where(AdminUser.id == user_id).limit(1))
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    user.password_hash = hash_password(payload.password)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import (
    create_admin_access_token,
    create_refresh_token_value,
    hash_value,
    verify_password,
)
from app.deps import get_current_admin, get_db
from app.models import AdminRefreshToken
from app.schemas import AdminLoginRequest, AdminMeResponse, AdminTokenPair, RefreshRequest
from app.services.audit import log_event
from app.services.rbac import AdminAuthContext, get_admin_user_with_relations
from app.services.serialization import to_admin_me

router = APIRouter(prefix="/admin/auth", tags=["AdminAuth"])


@router.post("/login", response_model=AdminTokenPair)
def admin_login(
    payload: AdminLoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AdminTokenPair:
    user = get_admin_user_with_relations(db, username=payload.username)
    if user is None or not user.is_active or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    roles = sorted(role.name for role in user.roles)
    permissions = sorted({permission.code for role in user.roles for permission in role.permissions})
    access_token, access_expires = create_admin_access_token(user.id, user.username, roles, permissions)

    refresh_raw = create_refresh_token_value()
    db.add(
        AdminRefreshToken(
            admin_user_id=user.id,
            token_hash=hash_value(refresh_raw),
            expires_at=datetime.now(UTC) + timedelta(seconds=settings.admin_refresh_token_ttl_seconds),
            user_agent=request.headers.get("user-agent", ""),
            ip_address=request.client.host if request.client else "unknown",
        )
    )
    log_event(db, action="admin.auth.login", admin_user_id=user.id, details={"username": user.username})
    db.commit()

    return AdminTokenPair(
        accessToken=access_token,
        expiresIn=access_expires,
        refreshToken=refresh_raw,
        refreshExpiresIn=settings.admin_refresh_token_ttl_seconds,
        roles=roles,
        permissions=permissions,
    )


@router.post("/refresh", response_model=AdminTokenPair)
def admin_refresh(
    payload: RefreshRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AdminTokenPair:
    if not payload.refresh_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing refresh token")

    token_hash = hash_value(payload.refresh_token)
    token = db.scalar(select(AdminRefreshToken).where(AdminRefreshToken.token_hash == token_hash).limit(1))
    if token is None or token.revoked_at is not None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")

    now = datetime.now(UTC)
    expires_at = token.expires_at.replace(tzinfo=UTC) if token.expires_at.tzinfo is None else token.expires_at
    if expires_at <= now:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token expired")

    user = get_admin_user_with_relations(db, user_id=token.admin_user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")

    token.revoked_at = now

    roles = sorted(role.name for role in user.roles)
    permissions = sorted({permission.code for role in user.roles for permission in role.permissions})
    access_token, access_expires = create_admin_access_token(user.id, user.username, roles, permissions)

    refresh_raw = create_refresh_token_value()
    db.add(
        AdminRefreshToken(
            admin_user_id=user.id,
            token_hash=hash_value(refresh_raw),
            expires_at=now + timedelta(seconds=settings.admin_refresh_token_ttl_seconds),
            user_agent=request.headers.get("user-agent", ""),
            ip_address=request.client.host if request.client else "unknown",
        )
    )

    log_event(db, action="admin.auth.refresh", admin_user_id=user.id)
    db.commit()

    return AdminTokenPair(
        accessToken=access_token,
        expiresIn=access_expires,
        refreshToken=refresh_raw,
        refreshExpiresIn=settings.admin_refresh_token_ttl_seconds,
        roles=roles,
        permissions=permissions,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def admin_logout(
    context: AdminAuthContext = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> Response:
    active_tokens = db.scalars(
        select(AdminRefreshToken).where(
            AdminRefreshToken.admin_user_id == context.user.id,
            AdminRefreshToken.revoked_at.is_(None),
        )
    ).all()
    now = datetime.now(UTC)
    for token in active_tokens:
        token.revoked_at = now

    log_event(db, action="admin.auth.logout", admin_user_id=context.user.id)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=AdminMeResponse)
def admin_me(context: AdminAuthContext = Depends(get_current_admin)) -> AdminMeResponse:
    return to_admin_me(context.user)

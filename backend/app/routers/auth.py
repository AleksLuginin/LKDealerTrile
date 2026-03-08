from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.rate_limit import FixedWindowRateLimiter
from app.core.security import (
    create_access_token,
    create_refresh_token_value,
    generate_numeric_code,
    hash_value,
)
from app.deps import get_current_client, get_db
from app.models import AccountStatus, Client, OtpRequest, RefreshToken
from app.schemas import (
    LoginWithPasswordRequest,
    RefreshRequest,
    RequestOtpRequest,
    RequestOtpResponse,
    TokenPair,
    VerifyOtpRequest,
)
from app.services.audit import log_event
from app.services.otp import resolve_destination

router = APIRouter(prefix="/auth", tags=["Auth"])

_rate_limiter = FixedWindowRateLimiter(
    max_requests=settings.auth_rate_limit_max_requests,
    window_seconds=settings.auth_rate_limit_window_seconds,
)


def _too_many(retry_after: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={"code": "too_many_requests", "message": "Too many requests", "retryAfter": retry_after},
        headers={"Retry-After": str(retry_after)},
    )


def _issue_client_tokens(
    *,
    db: Session,
    client: Client,
    ip: str,
    user_agent: str,
) -> TokenPair:
    now = datetime.now(UTC)
    access_token, access_expires_in = create_access_token(client.id, client.inn)
    refresh_raw = create_refresh_token_value()
    db.add(
        RefreshToken(
            client_id=client.id,
            token_hash=hash_value(refresh_raw),
            expires_at=now + timedelta(seconds=settings.refresh_token_ttl_seconds),
            user_agent=user_agent,
            ip_address=ip,
        )
    )
    log_event(db, action="auth.login_success", client_id=client.id, inn=client.inn)
    db.commit()
    return TokenPair(
        accessToken=access_token,
        expiresIn=access_expires_in,
        refreshToken=refresh_raw,
        refreshExpiresIn=settings.refresh_token_ttl_seconds,
    )


@router.post("/login", response_model=TokenPair)
def login_with_password(
    payload: LoginWithPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenPair:
    ip = request.client.host if request.client else "unknown"
    allowed, retry_after = _rate_limiter.allow(f"password-login:{payload.inn}:{ip}")
    if not allowed:
        raise _too_many(retry_after)

    client = db.scalar(select(Client).where(Client.inn == payload.inn).limit(1))
    if client is None or client.status != AccountStatus.active:
        log_event(db, action="auth.login_failed", inn=payload.inn, details={"reason": "not_configured"})
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    if payload.password != settings.client_default_password:
        log_event(db, action="auth.login_failed", inn=payload.inn, details={"reason": "invalid_password"})
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    return _issue_client_tokens(
        db=db,
        client=client,
        ip=ip,
        user_agent=request.headers.get("user-agent", ""),
    )


@router.post("/request-otp", response_model=RequestOtpResponse)
def request_otp(
    payload: RequestOtpRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> RequestOtpResponse:
    ip = request.client.host if request.client else "unknown"
    allowed, retry_after = _rate_limiter.allow(f"otp-request:{payload.inn}:{ip}")
    if not allowed:
        raise _too_many(retry_after)

    client = db.scalar(select(Client).where(Client.inn == payload.inn).limit(1))
    destination, masked_destination = resolve_destination(client, payload.channel)

    code = generate_numeric_code(settings.otp_code_length)
    otp_request = OtpRequest(
        inn=payload.inn,
        channel=payload.channel,
        code_hash=hash_value(code),
        masked_destination=masked_destination,
        expires_at=datetime.now(UTC) + timedelta(seconds=settings.otp_ttl_seconds),
    )
    db.add(otp_request)

    log_event(
        db,
        action="auth.request_otp",
        inn=payload.inn,
        details={"channel": payload.channel.value, "destination": masked_destination, "sent": bool(destination)},
    )
    db.commit()

    response.headers["X-RateLimit-Limit"] = str(settings.auth_rate_limit_max_requests)
    response.headers["X-RateLimit-Remaining"] = "unknown"

    return RequestOtpResponse(
        requestId=otp_request.id,
        ttlSeconds=settings.otp_ttl_seconds,
        resendAfterSeconds=settings.otp_resend_after_seconds,
        maskedDestination=masked_destination,
        debugCode=code if settings.otp_debug_return_code else None,
    )


@router.post("/verify-otp", response_model=TokenPair)
def verify_otp(
    payload: VerifyOtpRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenPair:
    ip = request.client.host if request.client else "unknown"
    allowed, retry_after = _rate_limiter.allow(f"otp-verify:{payload.inn}:{ip}")
    if not allowed:
        raise _too_many(retry_after)

    otp_request = db.get(OtpRequest, payload.request_id)
    if otp_request is None or otp_request.inn != payload.inn:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid OTP")

    now = datetime.now(UTC)
    expires_at = otp_request.expires_at.replace(tzinfo=UTC) if otp_request.expires_at.tzinfo is None else otp_request.expires_at

    if otp_request.consumed_at is not None or expires_at <= now:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid OTP")

    if otp_request.attempts_used >= settings.otp_max_attempts:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OTP attempts exceeded")

    if otp_request.code_hash != hash_value(payload.code):
        otp_request.attempts_used += 1
        log_event(db, action="auth.verify_otp_failed", inn=payload.inn, details={"reason": "bad_code"})
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid OTP")

    client = db.scalar(select(Client).where(Client.inn == payload.inn).limit(1))
    if client is None or client.status != AccountStatus.active:
        log_event(db, action="auth.verify_otp_failed", inn=payload.inn, details={"reason": "not_configured"})
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Access is not configured")

    otp_request.consumed_at = now
    return _issue_client_tokens(
        db=db,
        client=client,
        ip=ip,
        user_agent=request.headers.get("user-agent", ""),
    )


@router.post("/refresh", response_model=TokenPair)
def refresh_token(payload: RefreshRequest, request: Request, db: Session = Depends(get_db)) -> TokenPair:
    if not payload.refresh_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing refresh token")

    hashed = hash_value(payload.refresh_token)
    token = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hashed).limit(1))
    if token is None or token.revoked_at is not None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")

    now = datetime.now(UTC)
    expires_at = token.expires_at.replace(tzinfo=UTC) if token.expires_at.tzinfo is None else token.expires_at
    if expires_at <= now:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token expired")

    client = db.get(Client, token.client_id)
    if client is None or client.status != AccountStatus.active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")

    token.revoked_at = now

    access_token, access_expires_in = create_access_token(client.id, client.inn)
    new_refresh_raw = create_refresh_token_value()
    db.add(
        RefreshToken(
            client_id=client.id,
            token_hash=hash_value(new_refresh_raw),
            expires_at=now + timedelta(seconds=settings.refresh_token_ttl_seconds),
            user_agent=request.headers.get("user-agent", ""),
            ip_address=request.client.host if request.client else "unknown",
        )
    )
    log_event(db, action="auth.refresh", client_id=client.id, inn=client.inn)
    db.commit()

    return TokenPair(
        accessToken=access_token,
        expiresIn=access_expires_in,
        refreshToken=new_refresh_raw,
        refreshExpiresIn=settings.refresh_token_ttl_seconds,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(client: Client = Depends(get_current_client), db: Session = Depends(get_db)) -> Response:
    active_tokens = db.scalars(
        select(RefreshToken).where(
            RefreshToken.client_id == client.id,
            RefreshToken.revoked_at.is_(None),
        )
    ).all()
    now = datetime.now(UTC)
    for token in active_tokens:
        token.revoked_at = now

    log_event(db, action="auth.logout", client_id=client.id, inn=client.inn)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

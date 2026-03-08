from __future__ import annotations

from app.models import Client, OtpChannel


def mask_email(email: str) -> str:
    local, domain = email.split("@", maxsplit=1)
    if len(local) <= 2:
        local_masked = local[0] + "*"
    else:
        local_masked = local[0] + "*" * (len(local) - 2) + local[-1]
    return f"{local_masked}@{domain}"


def mask_phone(phone: str) -> str:
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) < 4:
        return "***"
    return "***" + digits[-4:]


def resolve_destination(client: Client | None, channel: OtpChannel) -> tuple[str | None, str | None]:
    if client is None:
        return None, None

    if channel == OtpChannel.sms and client.otp_phone:
        return client.otp_phone, mask_phone(client.otp_phone)

    if client.otp_email:
        return client.otp_email, mask_email(client.otp_email)

    if client.otp_phone:
        return client.otp_phone, mask_phone(client.otp_phone)

    return None, None

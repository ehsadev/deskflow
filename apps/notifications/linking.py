"""User channel connections: Telegram linking and WhatsApp verification.

Both flows follow the same rule: the DeskFlow session only asks for a link; the
*provider* reports back which external account proved ownership, through a
signed webhook. A chat id or phone number typed into a form is never treated as
proof.

All secrets are stored as hashes: link tokens and verification codes are
single-use, short-lived, and compared in constant time. Rate limits bound both
token creation and verification attempts.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User

from .models import (
    TelegramLink,
    TelegramLinkToken,
    WhatsAppLink,
    WhatsAppVerification,
)

_PHONE_ALLOWED = re.compile(r"[\s().-]")
_PHONE_RE = re.compile(r"^\+[1-9]\d{7,14}$")
_VERIFICATION_CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")


class LinkError(Exception):
    """A user-facing connection failure. Messages are safe to render."""


def _hash(value: str) -> str:
    """Keyed hash: a database dump alone cannot replay a pending token/code."""
    key = settings.SECRET_KEY.encode("utf-8")
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()


def normalize_phone_number(raw: str) -> str:
    """Return an E.164 number or raise `LinkError`.

    Accepts common separators but requires a leading `+` and a country code;
    guessing a country would silently connect the wrong number.
    """
    cleaned = _PHONE_ALLOWED.sub("", (raw or "").strip())
    if not _PHONE_RE.match(cleaned):
        raise LinkError(
            "Enter the phone number in international format, for example +14155550123."
        )
    return cleaned


# --- Telegram -----------------------------------------------------------------


def create_telegram_link_token(user: User) -> tuple[str, TelegramLinkToken]:
    """Create a single-use link token and return it with the `t.me` URL."""
    if not settings.TELEGRAM_ENABLED:
        raise LinkError("Telegram is not enabled on this server.")
    username = settings.TELEGRAM_BOT_USERNAME.lstrip("@")
    if not settings.TELEGRAM_BOT_TOKEN or not username:
        raise LinkError("Telegram is not configured on this server.")
    if not settings.TELEGRAM_WEBHOOK_SECRET:
        raise LinkError("The Telegram webhook is not configured on this server.")

    now = timezone.now()
    window_start = now - timedelta(hours=1)
    with transaction.atomic():
        recent = TelegramLinkToken.objects.filter(
            user=user, created_at__gte=window_start
        ).count()
        if recent >= settings.TELEGRAM_LINK_MAX_PER_HOUR:
            raise LinkError("Too many Telegram link attempts. Try again later.")

        # One live token at a time: requesting a new link invalidates the old.
        TelegramLinkToken.objects.filter(user=user, consumed_at__isnull=True).update(
            consumed_at=now
        )
        raw = secrets.token_urlsafe(32)
        token = TelegramLinkToken.objects.create(
            user=user,
            token_hash=_hash(raw),
            expires_at=now + timedelta(seconds=settings.TELEGRAM_LINK_TTL_SECONDS),
        )
    return f"https://t.me/{username}?start={raw}", token


def complete_telegram_link(*, raw_token: str, chat_id: str) -> User:
    """Consume a link token for the Telegram chat that used it.

    Called only from the verified bot webhook, where `chat_id` is what Telegram
    reports for the account that sent `/start`.
    """
    if not raw_token or not chat_id:
        raise LinkError("This Telegram link is not valid.")
    token_hash = _hash(raw_token)
    now = timezone.now()

    with transaction.atomic():
        token = (
            TelegramLinkToken.objects.select_for_update()
            .select_related("user")
            .filter(token_hash=token_hash)
            .first()
        )
        if token is None or token.consumed_at is not None:
            raise LinkError("This Telegram link has already been used.")
        if token.expires_at <= now:
            raise LinkError("This Telegram link has expired. Create a new one.")
        if not token.user.is_active:
            raise LinkError("This account is not active.")

        if (
            TelegramLink.objects.filter(chat_id=chat_id)
            .exclude(user_id=token.user_id)
            .exists()
        ):
            raise LinkError("That Telegram account is already linked to another user.")

        token.consumed_at = now
        token.save(update_fields=["consumed_at", "updated_at"])
        # Any other pending tokens for this user are spent by this success.
        TelegramLinkToken.objects.filter(
            user_id=token.user_id, consumed_at__isnull=True
        ).update(consumed_at=now)

        TelegramLink.objects.update_or_create(
            user_id=token.user_id,
            defaults={
                "chat_id": str(chat_id)[:64],
                "is_verified": True,
                "verified_at": now,
            },
        )
    return token.user


def disconnect_telegram(user: User) -> bool:
    with transaction.atomic():
        TelegramLinkToken.objects.filter(user=user, consumed_at__isnull=True).update(
            consumed_at=timezone.now()
        )
        deleted, _ = TelegramLink.objects.filter(user=user).delete()
    return bool(deleted)


# --- WhatsApp -----------------------------------------------------------------


def start_whatsapp_verification(user: User, phone_number: str) -> tuple[str, str]:
    """Create a verification challenge; return (normalized number, code).

    The code is displayed to the signed-in user, who must send it *from* the
    phone number through WhatsApp. The webhook that receives it is the proof of
    ownership.
    """
    if not settings.WHATSAPP_ENABLED:
        raise LinkError("WhatsApp is not enabled on this server.")
    if not settings.WHATSAPP_BUSINESS_NUMBER:
        raise LinkError("WhatsApp is not configured on this server.")
    number = normalize_phone_number(phone_number)

    now = timezone.now()
    window_start = now - timedelta(hours=1)
    with transaction.atomic():
        recent = WhatsAppVerification.objects.filter(
            user=user, created_at__gte=window_start
        ).count()
        if recent >= settings.WHATSAPP_CHALLENGE_MAX_PER_HOUR:
            raise LinkError("Too many WhatsApp verification attempts. Try again later.")
        if WhatsAppLink.objects.filter(phone_number=number).exclude(user=user).exists():
            raise LinkError("That number is already connected to another account.")

        WhatsAppVerification.objects.filter(user=user, consumed_at__isnull=True).update(
            consumed_at=now
        )
        code = f"{secrets.randbelow(1_000_000):06d}"
        WhatsAppVerification.objects.create(
            user=user,
            phone_number=number,
            code_hash=_hash(f"{number}:{code}"),
            expires_at=now + timedelta(seconds=settings.WHATSAPP_CHALLENGE_TTL_SECONDS),
        )
    return number, code


def verify_whatsapp_code(*, phone_number: str, text: str) -> User | None:
    """Complete a challenge from an inbound WhatsApp message.

    Returns the verified user, or None when the message carries no usable code.
    A wrong code burns an attempt; exhausting the attempts consumes the
    challenge so it cannot be brute-forced.
    """
    match = _VERIFICATION_CODE_RE.search(text or "")
    if match is None:
        return None
    code = match.group(1)
    number = normalize_phone_number(phone_number)
    now = timezone.now()

    with transaction.atomic():
        challenge = (
            WhatsAppVerification.objects.select_for_update()
            .filter(phone_number=number, consumed_at__isnull=True)
            .order_by("-created_at")
            .first()
        )
        if challenge is None or challenge.expires_at <= now:
            return None
        if challenge.attempts >= settings.WHATSAPP_CHALLENGE_MAX_ATTEMPTS:
            challenge.consumed_at = now
            challenge.save(update_fields=["consumed_at", "updated_at"])
            return None

        if not hmac.compare_digest(challenge.code_hash, _hash(f"{number}:{code}")):
            challenge.attempts += 1
            update_fields = ["attempts", "updated_at"]
            if challenge.attempts >= settings.WHATSAPP_CHALLENGE_MAX_ATTEMPTS:
                challenge.consumed_at = now
                update_fields.append("consumed_at")
            challenge.save(update_fields=update_fields)
            return None

        user = User.objects.filter(pk=challenge.user_id, is_active=True).first()
        if user is None:
            return None
        if (
            WhatsAppLink.objects.filter(phone_number=number)
            .exclude(user_id=challenge.user_id)
            .exists()
        ):
            return None

        challenge.consumed_at = now
        challenge.save(update_fields=["consumed_at", "updated_at"])
        WhatsAppLink.objects.update_or_create(
            user_id=challenge.user_id,
            defaults={
                "phone_number": number,
                "is_verified": True,
                "verified_at": now,
                "opted_in_at": now,
                "opted_out_at": None,
            },
        )
    return user


def disconnect_whatsapp(user: User) -> bool:
    """Record opt-out; the row is kept as the consent history."""
    updated = WhatsAppLink.objects.filter(user=user, opted_out_at__isnull=True).update(
        is_verified=False,
        opted_out_at=timezone.now(),
        updated_at=timezone.now(),
    )
    WhatsAppVerification.objects.filter(user=user, consumed_at__isnull=True).update(
        consumed_at=timezone.now()
    )
    return bool(updated)


__all__ = [
    "LinkError",
    "complete_telegram_link",
    "create_telegram_link_token",
    "disconnect_telegram",
    "disconnect_whatsapp",
    "normalize_phone_number",
    "start_whatsapp_verification",
    "verify_whatsapp_code",
]

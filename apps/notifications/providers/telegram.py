"""Telegram Bot API provider.

A bot may only message a user who has started a conversation with it, so a
verified `TelegramLink` is required. Without a configured token the provider
reports itself unconfigured and deliveries are marked SKIPPED instead of
retrying forever.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings

from ..models import Channel, NotificationDelivery, TelegramLink
from .base import DeliveryOutcome
from .http import post_json
from .sanitize import sanitize_outcome_detail


class TelegramProvider:
    channel = Channel.TELEGRAM

    def __init__(self, token: str | None = None, transport: Any = post_json) -> None:
        self._token = token if token is not None else settings.TELEGRAM_BOT_TOKEN
        self._post = transport

    def is_configured(self) -> bool:
        return bool(self._token)

    def _message_text(self, delivery: NotificationDelivery) -> str:
        notification = delivery.notification
        lines = [f"*{notification.title}*"]
        if notification.body:
            lines.append(notification.body)
        if notification.url:
            base = settings.SITE_BASE_URL.rstrip("/")
            lines.append(f"{base}{notification.url}")
        return "\n".join(lines)

    def send(self, delivery: NotificationDelivery) -> DeliveryOutcome:
        if not self.is_configured():
            return DeliveryOutcome.skipped("telegram token is not configured")

        recipient = delivery.notification.recipient
        link = TelegramLink.objects.filter(user=recipient, is_verified=True).first()
        if link is None:
            return DeliveryOutcome.skipped("recipient has no verified telegram link")

        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        payload = {
            "chat_id": link.chat_id,
            "text": self._message_text(delivery),
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        }
        ok, detail = self._post(url, payload, 10)
        if ok:
            return DeliveryOutcome.sent(detail)
        # 403 means the user blocked the bot: permanent, do not retry.
        if "403" in detail:
            link.is_verified = False
            link.save(update_fields=["is_verified", "updated_at"])
            return DeliveryOutcome.failed(
                sanitize_outcome_detail(f"telegram blocked by recipient: {detail}"),
                retryable=False,
            )
        # `post_json` builds details from structured fields only; the boundary
        # here also covers custom transports that may return raw text.
        return DeliveryOutcome.failed(sanitize_outcome_detail(detail))

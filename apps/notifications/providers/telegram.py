"""Telegram Bot API provider.

A bot may only message a user who has started a conversation with it, so a
verified `TelegramLink` is required; that link is created by the bot webhook,
never by a client-supplied chat id.

Messages are sent as plain text. Markdown was used previously, but user-supplied
titles and bodies contain characters that make Telegram's parser reject an
otherwise valid message with a permanent 400.

Error classification is explicit and permanent failures are never retried:
401/403 (token revoked, bot blocked), 400/404 (chat not found) end the delivery;
429 and transport failures stay retryable, because Telegram's own rate limit and
network blips recover on their own.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings

from ..models import Channel, NotificationDelivery, TelegramLink
from .base import DeliveryOutcome
from .http import post_json_full
from .sanitize import sanitize_outcome_detail

PERMANENT_HTTP_STATUSES = frozenset({400, 401, 403, 404})


def http_status(detail: str) -> int | None:
    """Extract an HTTP status from a sanitized `HTTP <code>; ...` detail."""
    prefix, _, rest = detail.partition(" ")
    if prefix != "HTTP":
        return None
    candidate = rest.split(";", 1)[0].strip()
    return int(candidate) if candidate.isdigit() else None


class TelegramProvider:
    channel = Channel.TELEGRAM

    def __init__(
        self, token: str | None = None, transport: Any = post_json_full
    ) -> None:
        self._token = token if token is not None else settings.TELEGRAM_BOT_TOKEN
        self._post = transport

    def is_configured(self) -> bool:
        return bool(self._token)

    def _message_text(self, delivery: NotificationDelivery) -> str:
        notification = delivery.notification
        lines = [notification.title]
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
            "disable_web_page_preview": True,
        }
        result = self._post(url, payload, settings.NOTIFICATION_HTTP_TIMEOUT)
        if len(result) == 2:  # transports predating message ids
            ok, detail = result
            message_id = ""
        else:
            ok, detail, message_id = result

        detail = sanitize_outcome_detail(detail)
        if ok:
            return DeliveryOutcome.sent(detail, message_id=message_id)

        status = http_status(detail)
        if status == 403:
            # The user blocked the bot: the link is dead until they reconnect.
            link.is_verified = False
            link.save(update_fields=["is_verified", "updated_at"])
        return DeliveryOutcome.failed(
            detail or "telegram delivery failed",
            retryable=status not in PERMANENT_HTTP_STATUSES,
        )

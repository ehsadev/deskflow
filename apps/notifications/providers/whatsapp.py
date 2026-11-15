"""WhatsApp Business Cloud API provider.

Business-initiated messages must use a pre-approved template, so this provider
sends a template with two body parameters rather than free-form text. Live use
requires a Meta business account, a phone number id, and an approved template;
without them the provider is unconfigured and deliveries are SKIPPED.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings

from ..models import Channel, NotificationDelivery, WhatsAppLink
from .base import DeliveryOutcome
from .http import post_json
from .sanitize import sanitize_outcome_detail


class WhatsAppProvider:
    channel = Channel.WHATSAPP

    def __init__(
        self,
        phone_number_id: str | None = None,
        access_token: str | None = None,
        template_name: str | None = None,
        transport: Any = post_json,
    ) -> None:
        self._phone_number_id = (
            phone_number_id
            if phone_number_id is not None
            else settings.WHATSAPP_PHONE_NUMBER_ID
        )
        self._access_token = (
            access_token if access_token is not None else settings.WHATSAPP_ACCESS_TOKEN
        )
        self._template_name = template_name or settings.WHATSAPP_TEMPLATE_NAME
        self._post = transport

    def is_configured(self) -> bool:
        return bool(self._phone_number_id and self._access_token)

    def send(self, delivery: NotificationDelivery) -> DeliveryOutcome:
        if not self.is_configured():
            return DeliveryOutcome.skipped("whatsapp credentials are not configured")

        recipient = delivery.notification.recipient
        link = WhatsAppLink.objects.filter(user=recipient, is_verified=True).first()
        if link is None:
            return DeliveryOutcome.skipped("recipient has no verified whatsapp number")
        if link.opted_in_at is None:
            return DeliveryOutcome.skipped("recipient has no recorded whatsapp opt-in")

        notification = delivery.notification
        url = f"https://graph.facebook.com/v21.0/{self._phone_number_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "to": link.phone_number,
            "type": "template",
            "template": {
                "name": self._template_name,
                "language": {"code": "en"},
                "components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": notification.title[:100]},
                            {"type": "text", "text": notification.body[:200] or "-"},
                        ],
                    }
                ],
            },
        }
        # The Cloud API requires the access token as a bearer credential. It
        # must not be placed in the URL, where proxies and exception logs could
        # capture it.
        ok, detail = self._post(
            url,
            payload,
            10,
            headers={"Authorization": f"Bearer {self._access_token}"},
        )
        if ok:
            return DeliveryOutcome.sent(detail)
        # `post_json` builds details from structured fields only; the boundary
        # here also covers custom transports that may return raw text.
        detail = sanitize_outcome_detail(detail)
        if "131026" in detail or "invalid" in detail.lower():
            return DeliveryOutcome.failed(
                f"whatsapp rejected the recipient: {detail}", retryable=False
            )
        return DeliveryOutcome.failed(detail)

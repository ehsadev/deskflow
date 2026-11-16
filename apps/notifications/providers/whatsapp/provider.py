"""WhatsApp notification provider.

The dispatcher knows this class only. It resolves the configured adapter once
per instance, then hands it a normalized message. Provider selection, HTTP,
authentication, and error classification all live in the adapter.
"""

from __future__ import annotations

from typing import Any

from ...models import Channel, DeliveryStatus, NotificationDelivery, WhatsAppLink
from ..base import DeliveryOutcome
from ..sanitize import sanitize_outcome_detail
from .meta_cloud import MetaCloudAdapter


class WhatsAppProvider:
    channel = Channel.WHATSAPP

    def __init__(
        self,
        adapter: Any | None = None,
        *,
        phone_number_id: str | None = None,
        access_token: str | None = None,
        template_name: str | None = None,
        transport: Any = None,
    ) -> None:
        if adapter is not None:
            self._adapter = adapter
        else:
            kwargs: dict[str, Any] = {}
            if phone_number_id is not None:
                kwargs["phone_number_id"] = phone_number_id
            if access_token is not None:
                kwargs["access_token"] = access_token
            if template_name is not None:
                kwargs["template_name"] = template_name
            if transport is not None:
                kwargs["transport"] = transport
            self._adapter = MetaCloudAdapter(**kwargs)

    @property
    def adapter(self) -> Any:
        return self._adapter

    def is_configured(self) -> bool:
        """Whether this deployment can *send*; webhook settings are separate."""
        return not self._adapter.delivery_problems()

    def _link(self, delivery: NotificationDelivery) -> WhatsAppLink | None:
        recipient = delivery.notification.recipient
        link = WhatsAppLink.objects.filter(user=recipient, is_verified=True).first()
        if link is None:
            return None
        if link.opted_out_at is not None or link.opted_in_at is None:
            return None
        return link

    def send(self, delivery: NotificationDelivery) -> DeliveryOutcome:
        if not self.is_configured():
            return DeliveryOutcome.skipped("whatsapp credentials are not configured")

        link = self._link(delivery)
        if link is None:
            return DeliveryOutcome.skipped(
                "recipient has no verified, opted-in whatsapp number"
            )

        notification = delivery.notification
        result = self._adapter.send_template(
            phone_number=link.phone_number,
            title=notification.title[:100],
            body=notification.body[:200] or "-",
        )
        detail = sanitize_outcome_detail(result.detail)
        if result.status == DeliveryStatus.SENT:
            return DeliveryOutcome.sent(detail, message_id=result.message_id)
        return DeliveryOutcome.failed(
            detail or "whatsapp delivery failed", retryable=result.retryable
        )


__all__ = ["WhatsAppProvider"]

"""WhatsApp notification provider.

The dispatcher knows this class only. Adapter selection goes through the
authoritative registry (`providers/whatsapp/registry.py`), which is also what
availability checks and webhook replies use, so outbound delivery and every
other provider decision can never disagree about which provider is configured.

Selection is resolved lazily, on first use, for one reason: the channel provider
is built once by the channel registry, and a broken `WHATSAPP_PROVIDER` value
must make *WhatsApp* unavailable rather than break in-app or Telegram delivery.
A configuration error therefore becomes a safe `SKIPPED` outcome with a clear
reason instead of an exception inside the dispatcher.

Tests inject an adapter object; that is dependency injection, not a second
selection path.
"""

from __future__ import annotations

from ...models import Channel, DeliveryStatus, NotificationDelivery, WhatsAppLink
from ..base import DeliveryOutcome
from ..sanitize import sanitize_outcome_detail
from .base import WhatsAppAdapter
from .registry import WhatsAppConfigurationError, get_adapter


class WhatsAppProvider:
    channel = Channel.WHATSAPP

    def __init__(self, adapter: WhatsAppAdapter | None = None) -> None:
        self._adapter = adapter

    def _resolve(self) -> WhatsAppAdapter:
        """Return the injected adapter, or the configured one from the registry."""
        if self._adapter is None:
            self._adapter = get_adapter()
        return self._adapter

    @property
    def adapter(self) -> WhatsAppAdapter:
        return self._resolve()

    def is_configured(self) -> bool:
        """Whether this deployment can *send*; webhook settings are separate."""
        try:
            adapter = self._resolve()
        except WhatsAppConfigurationError:
            return False
        return not adapter.delivery_problems()

    def _link(self, delivery: NotificationDelivery) -> WhatsAppLink | None:
        recipient = delivery.notification.recipient
        link = WhatsAppLink.objects.filter(user=recipient, is_verified=True).first()
        if link is None:
            return None
        if link.opted_out_at is not None or link.opted_in_at is None:
            return None
        return link

    def send(self, delivery: NotificationDelivery) -> DeliveryOutcome:
        try:
            adapter = self._resolve()
        except WhatsAppConfigurationError:
            # The operator selected a provider that is not implemented. Say so
            # in the delivery row; never fall back to another provider.
            return DeliveryOutcome.skipped("whatsapp provider is not configured")

        if adapter.delivery_problems():
            return DeliveryOutcome.skipped("whatsapp credentials are not configured")

        link = self._link(delivery)
        if link is None:
            return DeliveryOutcome.skipped(
                "recipient has no verified, opted-in whatsapp number"
            )

        notification = delivery.notification
        result = adapter.send_template(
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

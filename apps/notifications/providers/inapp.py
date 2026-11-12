from __future__ import annotations

from ..models import Channel, NotificationDelivery
from .base import DeliveryOutcome


class InAppProvider:
    """In-app notifications need no external call: the row already exists."""

    channel = Channel.IN_APP

    def is_configured(self) -> bool:
        return True

    def send(self, delivery: NotificationDelivery) -> DeliveryOutcome:
        return DeliveryOutcome.sent("delivered in app")

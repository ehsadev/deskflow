"""Channel operations that are not part of business notification creation.

Currently that is the user-facing test message. It goes through the real
outbox row and the real dispatcher, so a test result means the provider path
works, not that a separate code path happened to run.
"""

from __future__ import annotations

from django.db import transaction

from apps.accounts.models import User

from .availability import channel_availability
from .dispatcher import dispatch_delivery
from .models import (
    EXTERNAL_CHANNELS,
    Channel,
    DeliveryStatus,
    EventType,
    Notification,
    NotificationDelivery,
)
from .preferences import user_has_channel


class ChannelError(Exception):
    """A user-facing channel failure; the message is safe to render."""


def _summarize(delivery: NotificationDelivery) -> str:
    if delivery.status == DeliveryStatus.SENT:
        return "Test message sent."
    if delivery.status == DeliveryStatus.SKIPPED:
        return f"Test message skipped: {delivery.last_error or 'not deliverable'}."
    if delivery.status == DeliveryStatus.FAILED:
        return f"Test message failed: {delivery.last_error or 'provider rejected it'}."
    return "Test message queued for retry by the dispatcher."


def send_test_message(user: User, channel: str) -> tuple[NotificationDelivery, str]:
    """Send one real message over `channel` and return the delivery + summary."""
    if channel not in EXTERNAL_CHANNELS:
        raise ChannelError("Only external channels can be tested.")

    availability = channel_availability(channel)
    if not availability.available:
        raise ChannelError(availability.reason or "This channel is not available.")
    if not user_has_channel(user, channel):
        raise ChannelError("Connect this channel before sending a test message.")

    with transaction.atomic():
        notification = Notification.objects.create(
            recipient=user,
            event_type=EventType.CHANNEL_TEST,
            title="DeskFlow test message",
            body="This is a test notification from your DeskFlow account.",
        )
        delivery = NotificationDelivery.objects.create(
            notification=notification,
            channel=channel,
            status=DeliveryStatus.PENDING,
        )

    dispatch_delivery(delivery.pk)
    delivery.refresh_from_db()
    return delivery, _summarize(delivery)


def connected_channels(user: User) -> dict[str, bool]:
    return {channel: user_has_channel(user, channel) for channel in EXTERNAL_CHANNELS}


__all__ = [
    "Channel",
    "ChannelError",
    "connected_channels",
    "send_test_message",
]

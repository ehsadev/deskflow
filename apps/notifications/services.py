"""Notification creation.

`notify()` never performs network I/O. It writes the notification and one
delivery row per target channel, then returns. External sends are the
dispatcher's job, which is what keeps a failed Telegram or WhatsApp call from
rolling back a committed business operation.
"""

from __future__ import annotations

import logging

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User

from .models import (
    Channel,
    DeliveryStatus,
    EventType,
    Notification,
    NotificationDelivery,
)
from .preferences import target_channels

logger = logging.getLogger("apps.notifications")


@transaction.atomic
def notify(
    *,
    recipient: User,
    organization=None,
    event_type: str,
    title: str,
    body: str = "",
    url: str = "",
    task=None,
    ticket=None,
    actor: User | None = None,
) -> Notification | None:
    """Create a notification for `recipient`.

    Returns None when the recipient is the actor: people do not need to be told
    about their own actions.
    """
    if actor is not None and actor.pk == recipient.pk:
        return None
    if not recipient.is_active:
        return None

    notification = Notification.objects.create(
        recipient=recipient,
        actor=actor,
        organization=organization,
        event_type=event_type,
        title=title[:200],
        body=body[:500],
        url=url[:300],
        task=task,
        ticket=ticket,
    )

    now = timezone.now()
    deliveries: list[NotificationDelivery] = []
    for channel in target_channels(recipient, event_type):
        if channel == Channel.IN_APP:
            # The notification row *is* the in-app message.
            deliveries.append(
                NotificationDelivery(
                    notification=notification,
                    channel=channel,
                    status=DeliveryStatus.SENT,
                    sent_at=now,
                )
            )
        else:
            deliveries.append(
                NotificationDelivery(
                    notification=notification,
                    channel=channel,
                    status=DeliveryStatus.PENDING,
                    next_attempt_at=now,
                )
            )
    NotificationDelivery.objects.bulk_create(deliveries)

    logger.info(
        "notification.created event=%s recipient=%s channels=%s",
        event_type,
        recipient.pk,
        [d.channel for d in deliveries],
    )
    return notification


__all__ = ["EventType", "notify"]

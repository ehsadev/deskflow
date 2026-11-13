"""Channel resolution.

A channel is usable only when two independent things hold:

1. the user has a verified destination for it (a push subscription, a verified
   Telegram chat, a verified WhatsApp number), and
2. the user has not disabled that event type on that channel.

In-app delivery is always available because the notification row itself is the
in-app message.
"""

from __future__ import annotations

from apps.accounts.models import User

from .models import (
    EXTERNAL_CHANNELS,
    Channel,
    NotificationPreference,
    PushSubscription,
    TelegramLink,
    WhatsAppLink,
)


def user_has_channel(user: User, channel: str) -> bool:
    if channel == Channel.IN_APP:
        return True
    if channel == Channel.WEB_PUSH:
        return PushSubscription.objects.filter(user=user, is_active=True).exists()
    if channel == Channel.TELEGRAM:
        return TelegramLink.objects.filter(user=user, is_verified=True).exists()
    if channel == Channel.WHATSAPP:
        return WhatsAppLink.objects.filter(user=user, is_verified=True).exists()
    return False


def preference_enabled(user: User, channel: str, event_type: str) -> bool:
    """Default-on semantics: only an explicit `is_enabled=False` disables."""
    pref = NotificationPreference.objects.filter(
        user=user, channel=channel, event_type=event_type
    ).first()
    return True if pref is None else pref.is_enabled


def target_channels(user: User, event_type: str) -> list[str]:
    channels = [Channel.IN_APP]
    for channel in EXTERNAL_CHANNELS:
        if user_has_channel(user, channel) and preference_enabled(
            user, channel, event_type
        ):
            channels.append(channel)
    return channels

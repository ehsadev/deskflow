"""Channel availability.

Availability is derived from three independent facts, and the UI and the
delivery pipeline read the same function:

1. the operator enabled the channel (`TELEGRAM_ENABLED`, `WHATSAPP_ENABLED`);
2. the server has every setting the channel needs, including the webhook
   secrets and public identifiers the *connection* flow requires;
3. for Web Push, the optional signing dependency is importable.

A channel that is not available must not be offered as a preference and must
not produce delivery rows. This is what stops the previous behaviour where the
Telegram and WhatsApp columns were rendered and selectable even though no
integration had ever been configured.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings

from .models import Channel
from .providers.webpush import WebPushProvider
from .providers.whatsapp.registry import WhatsAppConfigurationError, get_adapter


@dataclass(frozen=True)
class ChannelAvailability:
    channel: str
    enabled: bool
    configured: bool
    reason: str

    @property
    def available(self) -> bool:
        return self.enabled and self.configured and not self.reason


def _telegram_availability() -> ChannelAvailability:
    enabled = bool(settings.TELEGRAM_ENABLED)
    problems: list[str] = []
    if not settings.TELEGRAM_BOT_TOKEN:
        problems.append("TELEGRAM_BOT_TOKEN is not set")
    if not settings.TELEGRAM_BOT_USERNAME:
        problems.append("TELEGRAM_BOT_USERNAME is not set")
    if not settings.TELEGRAM_WEBHOOK_SECRET:
        problems.append("TELEGRAM_WEBHOOK_SECRET is not set")
    if problems:
        reason = "; ".join(problems)
    elif not enabled:
        reason = "Telegram is disabled by the operator"
    else:
        reason = ""
    return ChannelAvailability(
        channel=Channel.TELEGRAM,
        enabled=enabled,
        configured=not problems,
        reason=reason,
    )


def _whatsapp_availability() -> ChannelAvailability:
    enabled = bool(settings.WHATSAPP_ENABLED)
    try:
        problems = get_adapter().configuration_problems()
    except WhatsAppConfigurationError as exc:
        problems = [str(exc)]
    enabled_reason = "" if enabled else "WhatsApp is disabled by the operator"
    return ChannelAvailability(
        channel=Channel.WHATSAPP,
        enabled=enabled,
        configured=not problems,
        reason=enabled_reason or ("; ".join(problems)),
    )


def _webpush_availability() -> ChannelAvailability:
    provider = WebPushProvider()
    problems: list[str] = []
    if not settings.WEBPUSH_VAPID_PUBLIC_KEY or not settings.WEBPUSH_VAPID_PRIVATE_KEY:
        problems.append("VAPID keys are not configured")
    if not provider._subject:  # noqa: SLF001 - same module tree owns the rule
        problems.append("WEBPUSH_VAPID_SUBJECT must be a mailto: or https: URI")
    if provider._module is None:  # noqa: SLF001
        problems.append("pywebpush is not installed")
    return ChannelAvailability(
        channel=Channel.WEB_PUSH,
        enabled=True,
        configured=not problems,
        reason="; ".join(problems),
    )


def channel_availability(channel: str) -> ChannelAvailability:
    if channel == Channel.IN_APP:
        return ChannelAvailability(
            channel=Channel.IN_APP, enabled=True, configured=True, reason=""
        )
    if channel == Channel.TELEGRAM:
        return _telegram_availability()
    if channel == Channel.WHATSAPP:
        return _whatsapp_availability()
    if channel == Channel.WEB_PUSH:
        return _webpush_availability()
    return ChannelAvailability(
        channel=channel, enabled=False, configured=False, reason="Unknown channel"
    )


def all_availability() -> dict[str, ChannelAvailability]:
    return {
        channel: channel_availability(channel)
        for channel in (
            Channel.IN_APP,
            Channel.WEB_PUSH,
            Channel.TELEGRAM,
            Channel.WHATSAPP,
        )
    }


def channel_available(channel: str) -> bool:
    return channel_availability(channel).available


__all__ = [
    "ChannelAvailability",
    "all_availability",
    "channel_availability",
    "channel_available",
]

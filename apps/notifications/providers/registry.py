"""Provider registry.

Tests replace providers here instead of patching HTTP libraries, which keeps
the production code path intact and the assertions readable.
"""

from __future__ import annotations

from ..models import Channel
from .base import NotificationProvider
from .inapp import InAppProvider
from .telegram import TelegramProvider
from .webpush import WebPushProvider
from .whatsapp import WhatsAppProvider

_providers: dict[str, NotificationProvider] | None = None


def _build() -> dict[str, NotificationProvider]:
    instances: list[NotificationProvider] = [
        InAppProvider(),
        WebPushProvider(),
        TelegramProvider(),
        WhatsAppProvider(),
    ]
    return {provider.channel: provider for provider in instances}


def get_provider(channel: str) -> NotificationProvider:
    global _providers
    if _providers is None:
        _providers = _build()
    try:
        return _providers[channel]
    except KeyError:
        raise LookupError(f"No provider registered for channel {channel!r}") from None


def register_provider(provider: NotificationProvider) -> None:
    global _providers
    if _providers is None:
        _providers = _build()
    _providers[provider.channel] = provider


def reset_providers() -> None:
    """Clear the cache so settings changes take effect (used by tests)."""
    global _providers
    _providers = None


__all__ = ["Channel", "get_provider", "register_provider", "reset_providers"]

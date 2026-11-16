"""WhatsApp channel: a provider-neutral provider plus concrete adapters."""

from __future__ import annotations

from .base import WhatsAppAdapter, WhatsAppResult
from .meta_cloud import MetaCloudAdapter
from .provider import WhatsAppProvider
from .registry import (
    ADAPTER_FACTORIES,
    WhatsAppConfigurationError,
    get_adapter,
)

__all__ = [
    "ADAPTER_FACTORIES",
    "MetaCloudAdapter",
    "WhatsAppAdapter",
    "WhatsAppConfigurationError",
    "WhatsAppProvider",
    "WhatsAppResult",
    "get_adapter",
]

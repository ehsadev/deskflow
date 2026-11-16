"""WhatsApp adapter selection.

Selection is deterministic: the configured name must map to an implemented
adapter, otherwise the channel is a hard configuration error. There is no
fallback, because silently sending a message through a provider the operator
did not choose would be a correctness and privacy defect.
"""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .base import WhatsAppAdapter
from .meta_cloud import MetaCloudAdapter

ADAPTER_FACTORIES = {
    MetaCloudAdapter.name: MetaCloudAdapter,
}


class WhatsAppConfigurationError(ImproperlyConfigured):
    """Raised when the configured provider cannot be selected."""


def get_adapter(name: str | None = None) -> WhatsAppAdapter:
    selected = (name if name is not None else settings.WHATSAPP_PROVIDER or "").strip()
    factory = ADAPTER_FACTORIES.get(selected)
    if factory is None:
        supported = ", ".join(sorted(ADAPTER_FACTORIES))
        raise WhatsAppConfigurationError(
            f"Unknown WhatsApp provider {selected!r}; supported providers: {supported}."
        )
    return factory()


__all__ = [
    "ADAPTER_FACTORIES",
    "WhatsAppConfigurationError",
    "get_adapter",
]

"""WhatsApp adapter contract.

The notification domain knows only this interface. A provider adapter owns its
own URLs, payloads, authentication, and error vocabulary; swapping providers
must not touch `providers/whatsapp/provider.py`, the dispatcher, or any domain
service.

Capabilities are explicit. `supports_webhook` and `supports_inbound` are false
for an adapter that cannot receive provider callbacks; the connection flow then
has to be described accurately instead of pretending a webhook exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class WhatsAppResult:
    """Normalized adapter result.

    `status` uses `DeliveryStatus` values so the dispatcher treats every
    adapter identically. `retryable=False` is a permanent rejection.
    """

    status: str
    detail: str = ""
    retryable: bool = True
    message_id: str = ""


@runtime_checkable
class WhatsAppAdapter(Protocol):
    name: str
    supports_webhook: bool
    supports_inbound: bool

    def delivery_problems(self) -> list[str]:
        """Settings required to send a message (webhooks excluded)."""
        ...

    def configuration_problems(self) -> list[str]:
        """Missing or invalid settings, as operator-facing strings.

        Must not include any configured value: these strings are rendered in
        the admin and user UI.
        """
        ...

    def send_template(
        self, *, phone_number: str, title: str, body: str
    ) -> WhatsAppResult:
        """Send a business-initiated template message.

        Template content, name, and language are provider configuration, not
        message content: the title and body are the two body parameters the
        approved template declares.
        """
        ...

    def send_text(self, *, phone_number: str, text: str) -> WhatsAppResult:
        """Send free-form text.

        Only legal inside an open customer service window; adapters that cannot
        do this must return a non-retryable, explanatory result.
        """
        ...


__all__ = ["WhatsAppAdapter", "WhatsAppResult"]

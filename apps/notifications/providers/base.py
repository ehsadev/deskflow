"""The provider contract.

Business code depends on this interface only. Adding a channel means adding a
provider and registering it; nothing in tasks, tickets, or notifications.models
changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ..models import DeliveryStatus, NotificationDelivery


@dataclass(frozen=True)
class DeliveryOutcome:
    """Result of a single delivery attempt.

    `status` must be one of `DeliveryStatus` values. `retryable=False` marks a
    permanent failure such as a revoked subscription, which must not be retried.
    """

    status: str
    detail: str = ""
    retryable: bool = True
    # Provider-side message id, when the provider returns one. Persisted so an
    # asynchronously delivered status webhook can be matched back to the row.
    message_id: str = ""

    @classmethod
    def sent(cls, detail: str = "", *, message_id: str = "") -> "DeliveryOutcome":
        return cls(DeliveryStatus.SENT, detail=detail, message_id=message_id)

    @classmethod
    def skipped(cls, detail: str) -> "DeliveryOutcome":
        return cls(DeliveryStatus.SKIPPED, detail=detail, retryable=False)

    @classmethod
    def failed(cls, detail: str, *, retryable: bool = True) -> "DeliveryOutcome":
        return cls(DeliveryStatus.FAILED, detail=detail, retryable=retryable)


@runtime_checkable
class NotificationProvider(Protocol):
    channel: str

    def is_configured(self) -> bool:
        """Whether credentials and dependencies for this channel are present."""
        ...

    def send(self, delivery: NotificationDelivery) -> DeliveryOutcome:
        """Attempt delivery once. Must not raise for expected failures."""
        ...

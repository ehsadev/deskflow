"""Web Push provider.

Web Push delivery needs three things: a VAPID key pair, the `pywebpush`
dependency, and at least one active browser subscription for the recipient.
The provider reports itself unconfigured when the first two are missing, so the
dispatcher records `SKIPPED` instead of retrying something that cannot work.

Key material never leaves the server: `WEBPUSH_VAPID_PRIVATE_KEY` is only read
here and passed to `pywebpush`, and only the public key is ever rendered into a
template.

Per-subscription failures are contained. A dead endpoint (HTTP 404/410) is
deactivated so it is not retried forever, while the remaining subscriptions for
the same user are still attempted.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.utils import timezone

from ..models import Channel, NotificationDelivery, PushSubscription
from .base import DeliveryOutcome

logger = logging.getLogger("apps.notifications.webpush")

# Push services cap payloads at roughly 4 KiB. Keep a conservative ceiling so an
# oversized body never turns into a permanent 413 failure.
MAX_PAYLOAD_BYTES = 3072


def _load_webpush() -> Any | None:
    """Import the optional dependency lazily.

    Importing at module scope would make `pywebpush` mandatory for every
    deployment, including those that only use in-app notifications.
    """
    try:
        from pywebpush import WebPushException, webpush  # type: ignore

        return (webpush, WebPushException)
    except ImportError:  # pragma: no cover - exercised by faking the loader
        return None


def normalize_subject(raw: str | None) -> str:
    """Return a usable VAPID `sub` claim, or an empty string.

    RFC 8292 requires the `sub` claim to be a `mailto:` or `https:` URI, so
    `http:` is rejected along with bare email addresses, placeholders and empty
    values. Validating here keeps the failure legible and stops an unusable
    claim from reaching pywebpush, where it would surface as an opaque signing
    error.
    """
    value = (raw or "").strip()
    if not value:
        return ""

    if value.startswith("mailto:"):
        address = value[len("mailto:") :]
        # A path, query or fragment means this is not a plain contact address.
        if "@" not in address or any(ch in address for ch in "?#"):
            return ""
        return value

    if value.startswith("https://"):
        parts = urlsplit(value)
        return value if parts.netloc else ""

    return ""


class WebPushProvider:
    channel = Channel.WEB_PUSH

    def __init__(
        self,
        public_key: str | None = None,
        private_key: str | None = None,
        subject: str | None = None,
    ) -> None:
        self._public_key = (
            public_key if public_key is not None else settings.WEBPUSH_VAPID_PUBLIC_KEY
        )
        self._private_key = (
            private_key
            if private_key is not None
            else settings.WEBPUSH_VAPID_PRIVATE_KEY
        )
        self._subject = normalize_subject(
            subject if subject is not None else settings.WEBPUSH_VAPID_SUBJECT
        )
        self._module = _load_webpush()

    def is_configured(self) -> bool:
        return bool(
            self._public_key and self._private_key and self._subject and self._module
        )

    def _payload(self, delivery: NotificationDelivery) -> str:
        notification = delivery.notification
        payload = {
            "title": notification.title[:120],
            "body": notification.body[:500],
            "url": notification.url,
            "notification_id": str(notification.pk),
        }
        encoded = json.dumps(payload)
        if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
            payload["body"] = notification.body[:200]
            encoded = json.dumps(payload)
        return encoded

    @staticmethod
    def _is_https(endpoint: str) -> bool:
        # Stored endpoints are external input; `urlsplit` raises ValueError on
        # malformed authorities (e.g. invalid IPv6), so parse defensively and
        # treat anything unparsable as unusable.
        try:
            parts = urlsplit(endpoint)
        except ValueError:
            return False
        return parts.scheme == "https" and bool(parts.netloc)

    def send(self, delivery: NotificationDelivery) -> DeliveryOutcome:
        if not self._public_key or not self._private_key:
            return DeliveryOutcome.skipped("VAPID keys are not configured")
        if not self._subject:
            return DeliveryOutcome.skipped(
                "WEBPUSH_VAPID_SUBJECT must be a mailto: or https: URI"
            )
        if self._module is None:
            return DeliveryOutcome.skipped("pywebpush is not installed")

        webpush, web_push_exception = self._module

        subscriptions = list(
            PushSubscription.objects.filter(
                user=delivery.notification.recipient, is_active=True
            )
        )
        if not subscriptions:
            return DeliveryOutcome.skipped("recipient has no push subscription")

        payload = self._payload(delivery)
        vapid_claims = {"sub": self._subject}
        sent = 0
        failures: list[str] = []

        for subscription in subscriptions:
            if not self._is_https(subscription.endpoint):
                subscription.is_active = False
                subscription.save(update_fields=["is_active", "updated_at"])
                failures.append(
                    f"subscription {subscription.pk}: endpoint is not https"
                )
                continue

            try:
                webpush(
                    subscription_info={
                        "endpoint": subscription.endpoint,
                        "keys": {
                            "p256dh": subscription.p256dh,
                            "auth": subscription.auth,
                        },
                    },
                    data=payload,
                    vapid_private_key=self._private_key,
                    vapid_claims=dict(vapid_claims),
                    ttl=settings.WEBPUSH_TTL,
                )
            except web_push_exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (404, 410):
                    # The push service dropped this endpoint: stop paying for it.
                    subscription.is_active = False
                    subscription.save(update_fields=["is_active", "updated_at"])
                    failures.append(
                        f"subscription {subscription.pk}: expired ({status})"
                    )
                else:
                    # Only the status code is recorded: response bodies can echo
                    # the endpoint back, which is a capability URL.
                    failures.append(
                        f"subscription {subscription.pk}: rejected ({status})"
                    )
                logger.warning(
                    "webpush.subscription_failed subscription=%s status=%s",
                    subscription.pk,
                    status,
                )
            except Exception as exc:  # noqa: BLE001 - one bad endpoint must not stop the rest
                failures.append(f"subscription {subscription.pk}: {type(exc).__name__}")
                logger.warning(
                    "webpush.subscription_error subscription=%s error=%s",
                    subscription.pk,
                    type(exc).__name__,
                )
            else:
                sent += 1
                subscription.last_success_at = timezone.now()
                subscription.save(update_fields=["last_success_at", "updated_at"])

        if sent:
            return DeliveryOutcome.sent(
                f"{sent}/{len(subscriptions)} subscription(s) accepted the push"
            )
        # Every endpoint failed. Retrying is unlikely to help when the cause is
        # expired endpoints, but a transient push-service outage still should.
        return DeliveryOutcome.failed(
            "; ".join(failures) or "no push endpoint accepted the message"
        )

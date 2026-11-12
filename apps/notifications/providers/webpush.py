"""Web Push provider.

Web Push requires VAPID key material and a library that implements the
encryption and signing (`pywebpush`). DeskFlow does not bundle that dependency:
when it or the keys are missing, the provider is unconfigured and deliveries are
recorded as SKIPPED rather than silently pretending to have been delivered.

To activate: `pip install pywebpush` (pin it), generate VAPID keys, and set
WEBPUSH_VAPID_* in the environment.
"""

from __future__ import annotations

import json
from typing import Any

from django.conf import settings

from ..models import Channel, NotificationDelivery, PushSubscription
from .base import DeliveryOutcome


def _load_webpush() -> Any | None:
    try:
        from pywebpush import WebPushException, webpush  # type: ignore

        return (webpush, WebPushException)
    except ImportError:
        return None


class WebPushProvider:
    channel = Channel.WEB_PUSH

    def __init__(self, public_key: str | None = None, private_key: str | None = None) -> None:
        self._public_key = (
            public_key if public_key is not None else settings.WEBPUSH_VAPID_PUBLIC_KEY
        )
        self._private_key = (
            private_key if private_key is not None else settings.WEBPUSH_VAPID_PRIVATE_KEY
        )
        self._module = _load_webpush()

    def is_configured(self) -> bool:
        return bool(self._public_key and self._private_key and self._module)

    def _payload(self, delivery: NotificationDelivery) -> str:
        notification = delivery.notification
        return json.dumps(
            {
                "title": notification.title,
                "body": notification.body,
                "url": notification.url,
                "notification_id": notification.pk,
            }
        )

    def send(self, delivery: NotificationDelivery) -> DeliveryOutcome:
        if not self._public_key or not self._private_key:
            return DeliveryOutcome.skipped("VAPID keys are not configured")
        if self._module is None:
            return DeliveryOutcome.skipped("pywebpush is not installed")

        webpush, WebPushException = self._module
        subscriptions = PushSubscription.objects.filter(
            user=delivery.notification.recipient, is_active=True
        )
        if not subscriptions.exists():
            return DeliveryOutcome.skipped("recipient has no push subscription")

        payload = self._payload(delivery)
        sent_any = False
        last_error = ""
        for subscription in subscriptions:
            try:
                webpush(
                    subscription_info={
                        "endpoint": subscription.endpoint,
                        "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth},
                    },
                    data=payload,
                    vapid_private_key=self._private_key,
                    vapid_claims={"sub": settings.WEBPUSH_VAPID_SUBJECT},
                )
            except WebPushException as exc:
                last_error = str(exc)
                response = getattr(exc, "response", None)
                if response is not None and response.status_code in (404, 410):
                    # The subscription is gone; stop using it.
                    subscription.is_active = False
                    subscription.save(update_fields=["is_active", "updated_at"])
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                sent_any = True

        if sent_any:
            return DeliveryOutcome.sent("push accepted by the push service")
        return DeliveryOutcome.failed(last_error or "no push endpoint accepted the message")

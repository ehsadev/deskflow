"""Notification dispatcher.

Runs outside the request/transaction that created the notification, so an
external outage can never roll back business data. Each delivery is processed in
its own transaction and its outcome is persisted, which makes progress
observable and resumable.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import DeliveryStatus, NotificationDelivery
from .providers.registry import get_provider
from .providers.sanitize import exception_detail, sanitize_outcome_detail

logger = logging.getLogger("apps.notifications.dispatcher")


@dataclass
class DispatchReport:
    processed: int = 0
    sent: int = 0
    failed: int = 0
    skipped: int = 0
    retry_scheduled: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "processed": self.processed,
            "sent": self.sent,
            "failed": self.failed,
            "skipped": self.skipped,
            "retry_scheduled": self.retry_scheduled,
            "errors": self.errors,
        }


def dispatch_due(limit: int | None = None) -> DispatchReport:
    """Attempt every due delivery, at most `limit` of them."""
    limit = limit or settings.NOTIFICATION_DISPATCH_BATCH_SIZE
    report = DispatchReport()

    due_ids = list(
        NotificationDelivery.objects.due()
        .order_by("next_attempt_at")
        .values_list("pk", flat=True)[:limit]
    )

    for delivery_id in due_ids:
        report.processed += 1
        try:
            with transaction.atomic():
                delivery = (
                    NotificationDelivery.objects.select_for_update()
                    .select_related("notification", "notification__recipient")
                    .get(pk=delivery_id)
                )
                if delivery.status != DeliveryStatus.PENDING:
                    continue
                _attempt(delivery, report)
        except Exception as exc:  # noqa: BLE001 - one bad row must not stop the batch
            # Never log the traceback or str(exc): an unexpected exception can
            # embed the request URL (and therefore the Telegram bot token), a
            # bearer credential, or a provider response body. Only the safe
            # exception class name and the delivery id are surfaced, so the
            # batch continues and the failure stays diagnosable without
            # exposing credentials.
            safe_error = sanitize_outcome_detail(
                f"delivery {delivery_id}: {exception_detail(exc)}"
            )
            logger.error(
                "notification.dispatch.error delivery=%s error=%s",
                delivery_id,
                safe_error,
            )
            report.errors.append(safe_error)

    return report


def dispatch_delivery(delivery_id) -> DispatchReport:
    """Attempt one specific delivery now, under the same locking rules.

    Used by the user-facing test-message action and by nothing else: normal
    traffic still goes through `dispatch_due`. It is deliberately not a second
    pipeline - it takes the same lock and calls the same `_attempt`.
    """
    report = DispatchReport()
    with transaction.atomic():
        delivery = (
            NotificationDelivery.objects.select_for_update()
            .select_related("notification", "notification__recipient")
            .get(pk=delivery_id)
        )
        if delivery.status != DeliveryStatus.PENDING:
            return report
        report.processed = 1
        _attempt(delivery, report)
    return report


def _attempt(delivery: NotificationDelivery, report: DispatchReport) -> None:
    provider = get_provider(delivery.channel)

    if not provider.is_configured():
        delivery.status = DeliveryStatus.SKIPPED
        delivery.last_error = "provider is not configured"
        delivery.save(update_fields=["status", "last_error", "updated_at"])
        report.skipped += 1
        logger.info(
            "notification.skipped channel=%s delivery=%s", delivery.channel, delivery.pk
        )
        return

    outcome = provider.send(delivery)

    if outcome.status == DeliveryStatus.SENT:
        delivery.status = DeliveryStatus.SENT
        delivery.sent_at = timezone.now()
        delivery.last_error = ""
        delivery.attempts += 1
        if outcome.message_id:
            delivery.provider_message_id = outcome.message_id[:128]
        delivery.save(
            update_fields=[
                "status",
                "sent_at",
                "last_error",
                "attempts",
                "provider_message_id",
                "updated_at",
            ]
        )
        report.sent += 1
        logger.info(
            "notification.sent channel=%s delivery=%s", delivery.channel, delivery.pk
        )

    elif outcome.status == DeliveryStatus.SKIPPED:
        delivery.status = DeliveryStatus.SKIPPED
        delivery.last_error = sanitize_outcome_detail(outcome.detail)
        delivery.save(update_fields=["status", "last_error", "updated_at"])
        report.skipped += 1

    else:
        # Final boundary: nothing from a provider ever reaches `last_error`,
        # retry metadata, or the failure log without passing the sanitizer.
        error_detail = sanitize_outcome_detail(outcome.detail)
        delivery.schedule_retry(error=error_detail)
        if not outcome.retryable and delivery.status == DeliveryStatus.PENDING:
            delivery.status = DeliveryStatus.FAILED
            delivery.save(update_fields=["status", "updated_at"])
        if delivery.status == DeliveryStatus.FAILED:
            report.failed += 1
            logger.warning(
                "notification.failed channel=%s delivery=%s error=%s",
                delivery.channel,
                delivery.pk,
                error_detail,
            )
        else:
            report.retry_scheduled += 1
            logger.info(
                "notification.retry_scheduled channel=%s delivery=%s attempt=%s",
                delivery.channel,
                delivery.pk,
                delivery.attempts,
            )

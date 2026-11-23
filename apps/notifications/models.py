"""Notification domain models.

Architecture: a *notification* is the durable record shown in-app. Each attempt
to reach a person on a *channel* is a separate *delivery* row with its own
status, attempt count, and backoff timestamp. Business code only ever writes
notification + delivery rows inside its existing transaction; the dispatcher
performs the unreliable part (HTTP calls to external providers) afterwards.

This is a transactional outbox scoped to notifications. It is deliberately
implemented with database rows and a management command rather than Celery:
the requirement is a durable, retryable log, not distributed fan-out.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.identifiers import uuid7
from apps.core.models import TimeStampedModel


class Channel(models.TextChoices):
    IN_APP = "in_app", "In-app"
    WEB_PUSH = "web_push", "Web push"
    TELEGRAM = "telegram", "Telegram"
    WHATSAPP = "whatsapp", "WhatsApp"


EXTERNAL_CHANNELS: tuple[str, ...] = (
    Channel.WEB_PUSH,
    Channel.TELEGRAM,
    Channel.WHATSAPP,
)


class EventType(models.TextChoices):
    TASK_ASSIGNED = "task.assigned", "Task assigned"
    TASK_STATUS_CHANGED = "task.status_changed", "Task status changed"
    TASK_COMMENTED = "task.commented", "Task commented"
    TICKET_CREATED = "ticket.created", "Ticket created"
    TICKET_ASSIGNED = "ticket.assigned", "Ticket assigned"
    TICKET_COMMENTED = "ticket.commented", "Ticket commented"
    TICKET_STATUS_CHANGED = "ticket.status_changed", "Ticket status changed"
    MEMBERSHIP_CHANGED = "membership.changed", "Membership changed"
    CHANNEL_TEST = "channel.test", "Channel test"


class Audience(models.TextChoices):
    INTERNAL = "internal", "Internal"
    CLIENT = "client", "Client"


class NotificationQuerySet(models.QuerySet["Notification"]):
    def for_user(self, user) -> NotificationQuerySet:
        return self.filter(recipient=user)

    def unread(self) -> NotificationQuerySet:
        return self.filter(is_read=False)


class Notification(TimeStampedModel):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="triggered_notifications",
    )
    organization = models.ForeignKey(
        "organizations.Organization",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    event_type = models.CharField(max_length=48, choices=EventType.choices)
    # Inert audience schema (design §10.2, migration plan §7.1). Phase 5 adds
    # the columns and closes the audience vocabulary; every row is `internal`
    # until Phase 7 supplies the audience decision.
    audience = models.CharField(
        max_length=16,
        choices=Audience.choices,
        default=Audience.INTERNAL,
    )
    title = models.CharField(max_length=200)
    body = models.CharField(max_length=500, blank=True)
    url = models.CharField(max_length=300, blank=True)
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)

    task = models.ForeignKey(
        "tasks.Task",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    ticket = models.ForeignKey(
        "tickets.Ticket",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    # `object_type` + `object_id` are the authoritative reference for
    # authorization, rendering and links; the two foreign keys above stay as
    # lifecycle references only (design §10.2d). `object_type=""` means "no
    # reference" and is deliberately the only enum not constrained yet.
    object_type = models.CharField(max_length=32, blank=True)
    object_id = models.UUIDField(null=True, blank=True)
    payload_safe = models.BooleanField(default=True)

    objects = NotificationQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(event_type__in=[e.value for e in EventType]),
                name="notification_event_type_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(audience__in=[a.value for a in Audience]),
                name="notification_audience_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["recipient", "is_read", "-created_at"],
                name="notif_recipient_read_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.event_type} for {self.recipient}"

    def mark_read(self) -> None:
        if not self.is_read:
            self.is_read = True
            self.read_at = timezone.now()
            self.save(update_fields=["is_read", "read_at", "updated_at"])


class DeliveryStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    SENT = "sent", "Sent"
    FAILED = "failed", "Failed"
    SKIPPED = "skipped", "Skipped"


class NotificationDeliveryQuerySet(models.QuerySet["NotificationDelivery"]):
    def due(self) -> NotificationDeliveryQuerySet:
        return self.filter(
            status=DeliveryStatus.PENDING, next_attempt_at__lte=timezone.now()
        )


class NotificationDelivery(TimeStampedModel):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    notification = models.ForeignKey(
        Notification, on_delete=models.CASCADE, related_name="deliveries"
    )
    channel = models.CharField(max_length=16, choices=Channel.choices)
    status = models.CharField(
        max_length=16, choices=DeliveryStatus.choices, default=DeliveryStatus.PENDING
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(
        default=settings.NOTIFICATION_MAX_ATTEMPTS
    )
    last_error = models.TextField(blank=True)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True, blank=True)
    # Provider-side identifiers and delivery receipts. A WhatsApp message id
    # (wamid) is needed to match asynchronously delivered status webhooks; the
    # status is the provider's own vocabulary, kept verbatim but bounded and
    # only ever moved forward by the monotonic ranking in `webhooks.py`.
    provider_message_id = models.CharField(max_length=128, blank=True)
    provider_status = models.CharField(max_length=32, blank=True)
    provider_status_at = models.DateTimeField(null=True, blank=True)

    objects = NotificationDeliveryQuerySet.as_manager()

    class Meta:
        ordering = ["next_attempt_at", "pk"]
        verbose_name_plural = "notification deliveries"
        constraints = [
            # One delivery per channel per notification: the idempotency key.
            models.UniqueConstraint(
                fields=["notification", "channel"],
                name="unique_delivery_per_notification_channel",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=[s.value for s in DeliveryStatus]),
                name="delivery_status_valid",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "next_attempt_at"], name="delivery_due_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.channel} → {self.notification_id} ({self.status})"

    def schedule_retry(self, *, error: str) -> None:
        """Bounded exponential backoff; the delivery becomes FAILED when spent."""
        self.attempts += 1
        self.last_error = error[:2000]
        if self.attempts >= self.max_attempts:
            self.status = DeliveryStatus.FAILED
        else:
            self.status = DeliveryStatus.PENDING
            delay = min(30 * (2 ** (self.attempts - 1)), 3600)
            self.next_attempt_at = timezone.now() + timezone.timedelta(seconds=delay)
        self.save(
            update_fields=[
                "attempts",
                "last_error",
                "status",
                "next_attempt_at",
                "updated_at",
            ]
        )


class NotificationPreference(TimeStampedModel):
    """Explicit per-user opt-out. Absence of a row means "enabled"."""

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notification_preferences",
    )
    channel = models.CharField(max_length=16, choices=Channel.choices)
    event_type = models.CharField(max_length=48, choices=EventType.choices)
    is_enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "channel", "event_type"],
                name="unique_preference_per_user_channel_event",
            ),
        ]

    def __str__(self) -> str:
        state = "on" if self.is_enabled else "off"
        return f"{self.user} {self.channel}/{self.event_type} {state}"


class PushSubscription(TimeStampedModel):
    """A browser push endpoint. Endpoints are revoked by the push service."""

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="push_subscriptions",
    )
    endpoint = models.URLField(max_length=500, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    user_agent = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    last_success_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"push subscription for {self.user}"


class TelegramLink(TimeStampedModel):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="telegram_link",
    )
    chat_id = models.CharField(max_length=64, unique=True)
    is_verified = models.BooleanField(
        default=False,
        help_text="Only verified links receive messages: the bot cannot message "
        "a user who has not started a conversation with it.",
    )
    verified_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"telegram:{self.chat_id}"


class WhatsAppLink(TimeStampedModel):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="whatsapp_link",
    )
    phone_number = models.CharField(max_length=20, unique=True)
    is_verified = models.BooleanField(default=False)
    verified_at = models.DateTimeField(null=True, blank=True)
    opted_in_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Business-initiated WhatsApp messages require recorded opt-in.",
    )
    opted_out_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Set on opt-out; kept as the consent record rather than deleting the row.",
    )

    def __str__(self) -> str:
        return f"whatsapp:{self.phone_number}"


class TelegramLinkToken(TimeStampedModel):
    """A short-lived, single-use proof that a Telegram account belongs to a user.

    Only the SHA-256 of the token is stored, so a database read cannot replay a
    pending link. The token is spent by the bot webhook, which is the only
    channel that can report the Telegram account that actually used it.
    """

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="telegram_link_tokens",
    )
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "consumed_at"], name="tg_link_token_user_idx"),
        ]

    def __str__(self) -> str:
        state = "used" if self.consumed_at else "pending"
        return f"telegram link token ({state})"


class WhatsAppVerification(TimeStampedModel):
    """A pending phone-ownership challenge.

    The code is delivered the other way round: the user sends it from the phone
    number to the business account, and the provider webhook proves the number.
    Only a keyed hash of the code is stored.
    """

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="whatsapp_verifications",
    )
    phone_number = models.CharField(max_length=20)
    code_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["phone_number", "consumed_at"], name="wa_challenge_phone_idx"
            ),
        ]

    def __str__(self) -> str:
        state = "used" if self.consumed_at else "pending"
        return f"whatsapp verification ({state})"

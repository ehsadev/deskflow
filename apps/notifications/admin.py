from __future__ import annotations

from django.contrib import admin
from django.contrib import messages
from django.utils import timezone

from .models import (
    DeliveryStatus,
    Notification,
    NotificationDelivery,
    NotificationPreference,
    PushSubscription,
    TelegramLink,
    WhatsAppLink,
)


class DeliveryInline(admin.TabularInline):
    model = NotificationDelivery
    extra = 0
    readonly_fields = (
        "channel",
        "status",
        "attempts",
        "last_error",
        "next_attempt_at",
        "sent_at",
    )
    can_delete = False

    def has_add_permission(self, request, obj=None) -> bool:  # noqa: ARG002
        return False


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("created_at", "recipient", "event_type", "title", "is_read")
    list_filter = ("event_type", "is_read", "organization")
    search_fields = ("title", "body", "recipient__email")
    date_hierarchy = "created_at"
    readonly_fields = ("created_at", "updated_at", "read_at")
    inlines = [DeliveryInline]
    autocomplete_fields = ("recipient", "actor", "organization", "task", "ticket")


@admin.register(NotificationDelivery)
class NotificationDeliveryAdmin(admin.ModelAdmin):
    list_display = (
        "notification",
        "channel",
        "status",
        "attempts",
        "next_attempt_at",
        "provider_status",
    )
    list_filter = ("channel", "status", "provider_status")
    search_fields = ("notification__recipient__email", "notification__title")
    readonly_fields = (
        "created_at",
        "updated_at",
        "provider_message_id",
        "provider_status",
        "provider_status_at",
    )
    actions = ("requeue_failed",)

    @admin.action(description="Requeue selected failed deliveries")
    def requeue_failed(self, request, queryset) -> None:
        """Put terminal failures back in the outbox with a fresh attempt budget.

        This is the only requeue path, and it is explicit staff action. The
        previous provider message id is cleared because a new send produces a
        new one.
        """
        updated = queryset.filter(status=DeliveryStatus.FAILED).update(
            status=DeliveryStatus.PENDING,
            attempts=0,
            next_attempt_at=timezone.now(),
            provider_message_id="",
            provider_status="",
            provider_status_at=None,
            updated_at=timezone.now(),
        )
        self.message_user(
            request,
            f"{updated} failed delivery(ies) requeued.",
            level=messages.SUCCESS,
        )


@admin.register(NotificationPreference)
class NotificationPreferenceAdmin(admin.ModelAdmin):
    list_display = ("user", "channel", "event_type", "is_enabled")
    list_filter = ("channel", "event_type", "is_enabled")
    search_fields = ("user__email",)
    autocomplete_fields = ("user",)


@admin.register(PushSubscription)
class PushSubscriptionAdmin(admin.ModelAdmin):
    list_display = ("user", "endpoint", "is_active", "last_success_at", "created_at")
    list_filter = ("is_active",)
    search_fields = ("user__email", "endpoint")
    autocomplete_fields = ("user",)


@admin.register(TelegramLink)
class TelegramLinkAdmin(admin.ModelAdmin):
    list_display = ("user", "chat_id", "is_verified", "verified_at")
    list_filter = ("is_verified",)
    search_fields = ("user__email", "chat_id")
    autocomplete_fields = ("user",)


@admin.register(WhatsAppLink)
class WhatsAppLinkAdmin(admin.ModelAdmin):
    list_display = ("user", "phone_number", "is_verified", "opted_in_at")
    list_filter = ("is_verified",)
    search_fields = ("user__email", "phone_number")
    autocomplete_fields = ("user",)

from __future__ import annotations

from django.http import HttpRequest


def unread_notifications(request: HttpRequest) -> dict:
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"unread_notification_count": 0}
    from .models import Notification

    return {
        "unread_notification_count": Notification.objects.for_user(user)
        .unread()
        .count()
    }

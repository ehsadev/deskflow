from __future__ import annotations

import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import (
    EXTERNAL_CHANNELS,
    Channel,
    EventType,
    Notification,
    NotificationPreference,
    PushSubscription,
)


@login_required
def notification_list(request: HttpRequest) -> HttpResponse:
    notifications = Notification.objects.for_user(request.user)
    scope = request.GET.get("scope", "all")
    if scope == "unread":
        notifications = notifications.unread()

    paginator = Paginator(notifications, 30)
    page = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "notifications/notification_list.html",
        {"page_obj": page, "notifications": page.object_list, "scope": scope},
    )


@login_required
@require_POST
def mark_read(request: HttpRequest, pk: int) -> HttpResponse:
    notification = get_object_or_404(Notification, pk=pk, recipient=request.user)
    notification.mark_read()
    return redirect(request.POST.get("next") or "notifications:list")


@login_required
def open_notification(request: HttpRequest, pk: int) -> HttpResponse:
    notification = get_object_or_404(Notification, pk=pk, recipient=request.user)
    notification.mark_read()
    if notification.url:
        return redirect(notification.url)
    return redirect("notifications:list")


@login_required
@require_POST
def mark_all_read(request: HttpRequest) -> HttpResponse:
    updated = Notification.objects.for_user(request.user).unread().update(
        is_read=True, read_at=timezone.now()
    )
    messages.success(request, f"{updated} notification(s) marked as read.")
    return redirect("notifications:list")


@login_required
def preferences(request: HttpRequest) -> HttpResponse:
    channels = [Channel.IN_APP, *EXTERNAL_CHANNELS]
    stored = {
        (pref.channel, pref.event_type): pref.is_enabled
        for pref in NotificationPreference.objects.filter(user=request.user)
    }

    if request.method == "POST":
        rows = []
        for event_value, _label in EventType.choices:
            for channel in channels:
                rows.append(
                    NotificationPreference(
                        user=request.user,
                        channel=channel,
                        event_type=event_value,
                        is_enabled=f"pref:{channel}:{event_value}" in request.POST,
                    )
                )
        NotificationPreference.objects.bulk_create(
            rows,
            update_conflicts=True,
            unique_fields=["user", "channel", "event_type"],
            update_fields=["is_enabled", "updated_at"],
        )
        messages.success(request, "Notification preferences saved.")
        return redirect("notifications:preferences")

    matrix = []
    for event_value, event_label in EventType.choices:
        matrix.append(
            {
                "value": event_value,
                "label": event_label,
                "cells": [
                    {
                        "channel": channel,
                        "label": Channel(channel).label,
                        "key": f"pref:{channel}:{event_value}",
                        "enabled": stored.get((channel, event_value), True),
                    }
                    for channel in channels
                ],
            }
        )

    return render(
        request,
        "notifications/preferences.html",
        {"matrix": matrix, "channels": [Channel(c).label for c in channels]},
    )


@login_required
@require_POST
def push_subscribe(request: HttpRequest) -> JsonResponse:
    try:
        payload = json.loads(request.body.decode("utf-8"))
        endpoint = payload["endpoint"]
        keys = payload["keys"]
        p256dh = keys["p256dh"]
        auth = keys["auth"]
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"detail": "invalid subscription payload"}, status=400)

    if not endpoint.startswith("https://"):
        return JsonResponse({"detail": "endpoint must be https"}, status=400)

    subscription, created = PushSubscription.objects.update_or_create(
        endpoint=endpoint,
        defaults={
            "user": request.user,
            "p256dh": p256dh,
            "auth": auth,
            "user_agent": request.META.get("HTTP_USER_AGENT", "")[:255],
            "is_active": True,
        },
    )
    return JsonResponse({"id": subscription.pk, "created": created}, status=201)


@login_required
@require_POST
def push_unsubscribe(request: HttpRequest) -> HttpResponse:
    endpoint = request.POST.get("endpoint", "")
    updated = PushSubscription.objects.filter(
        user=request.user, endpoint=endpoint
    ).update(is_active=False)
    if updated:
        messages.success(request, "This browser will no longer receive push notifications.")
    return redirect("notifications:preferences")

"""Notification views.

The push subscription endpoints are the only place a browser can register a push
capability. They are deliberately narrow: authenticated, POST-only, CSRF
protected, validating, and scoped to the requesting user.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from apps.core.http import safe_redirect_target
from apps.organizations.middleware import SESSION_KEY

from .availability import all_availability
from .channels import ChannelError, send_test_message
from .linking import (
    LinkError,
    create_telegram_link_token,
    disconnect_telegram,
    disconnect_whatsapp,
    start_whatsapp_verification,
)
from .models import (
    EXTERNAL_CHANNELS,
    Channel,
    EventType,
    Notification,
    NotificationPreference,
    PushSubscription,
    TelegramLink,
    WhatsAppLink,
)
from .providers.whatsapp.registry import WhatsAppConfigurationError, get_adapter

# Push subscription key material is base64url. Reject anything that is not, so
# garbage cannot reach the push library and turn into a confusing failure.
_SUBSCRIPTION_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,200}={0,2}$")
_ENDPOINT_MAX_LENGTH = 500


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
def mark_read(request: HttpRequest, pk) -> HttpResponse:
    notification = get_object_or_404(Notification, pk=pk, recipient=request.user)
    notification.mark_read()
    return redirect(
        safe_redirect_target(
            request,
            request.POST.get("next"),
            fallback="notifications:list",
        )
    )


@login_required
def open_notification(request: HttpRequest, pk) -> HttpResponse:
    """Open a notification's target inside its own organization context.

    A notification can outlive the active organization selection: the user may
    be working in one workspace while the notification belongs to another one
    they still belong to. Switching the session before the redirect makes the
    tenant-scoped detail route resolve the object it names, without ever
    widening a queryset or trusting the stored URL.

    Every refusal path falls back to the notification list: a target is only
    followed when it is a same-origin path and its organization still has an
    active membership for this recipient.
    """
    notification = get_object_or_404(Notification, pk=pk, recipient=request.user)
    notification.mark_read()

    target = safe_redirect_target(request, notification.url, fallback="")
    if not target:
        return redirect("notifications:list")

    if notification.organization_id:
        membership = next(
            (
                item
                for item in request.memberships
                if item.organization_id == notification.organization_id
            ),
            None,
        )
        if membership is None:
            # The notification is the recipient's own record, so this is not a
            # 404; the destination, however, must stay out of reach.
            messages.info(
                request,
                "That notification's workspace is no longer available to you.",
            )
            return redirect("notifications:list")
        request.session[SESSION_KEY] = str(notification.organization_id)

    return redirect(target)


@login_required
@require_POST
def mark_all_read(request: HttpRequest) -> HttpResponse:
    updated = (
        Notification.objects.for_user(request.user)
        .unread()
        .update(is_read=True, read_at=timezone.now())
    )
    messages.success(request, f"{updated} notification(s) marked as read.")
    return redirect("notifications:list")


@login_required
def preferences(request: HttpRequest) -> HttpResponse:
    channels = [Channel.IN_APP, *EXTERNAL_CHANNELS]
    availability = all_availability()
    stored = {
        (pref.channel, pref.event_type): pref.is_enabled
        for pref in NotificationPreference.objects.filter(user=request.user)
    }

    if request.method == "POST":
        rows = []
        for event_value, _label in EventType.choices:
            for channel in channels:
                if availability[channel].available:
                    enabled = f"pref:{channel}:{event_value}" in request.POST
                else:
                    # An unavailable channel cannot be enabled, and an existing
                    # stored preference is not silently rewritten either.
                    enabled = stored.get((channel, event_value), True)
                rows.append(
                    NotificationPreference(
                        user=request.user,
                        channel=channel,
                        event_type=event_value,
                        is_enabled=enabled,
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
                        "available": availability[channel].available,
                        "reason": availability[channel].reason,
                    }
                    for channel in channels
                ],
            }
        )

    webpush_configured = availability[Channel.WEB_PUSH].available
    active_subscriptions = PushSubscription.objects.filter(
        user=request.user, is_active=True
    ).count()

    telegram_link = TelegramLink.objects.filter(
        user=request.user, is_verified=True
    ).first()
    whatsapp_link = WhatsAppLink.objects.filter(
        user=request.user,
        is_verified=True,
        opted_in_at__isnull=False,
        opted_out_at__isnull=True,
    ).first()

    return render(
        request,
        "notifications/preferences.html",
        {
            "matrix": matrix,
            "channels": [Channel(c).label for c in channels],
            # Only the public key ever reaches the template.
            "vapid_public_key": (
                settings.WEBPUSH_VAPID_PUBLIC_KEY if webpush_configured else ""
            ),
            "webpush_configured": webpush_configured,
            "active_push_subscriptions": active_subscriptions,
            "max_push_subscriptions": settings.WEBPUSH_MAX_SUBSCRIPTIONS_PER_USER,
            "availability": availability,
            "telegram_link": telegram_link,
            "whatsapp_link": whatsapp_link,
            "telegram_connect_url": request.session.pop("telegram_connect_url", ""),
            "whatsapp_challenge": request.session.pop("whatsapp_challenge", None),
        },
    )


@require_GET
def service_worker(request: HttpRequest) -> HttpResponse:
    """Serve the service worker from `/sw.js`.

    A service worker's scope is limited by its own URL, so it cannot live under
    `/static/` if it is to control pages. Serving the file this way keeps the
    JavaScript in `static/js/` (no build step, one source of truth) while giving
    it root scope.

    Public on purpose: the response contains no user data, and a worker fetch is
    same-origin. It must not be cached, or a browser can keep running old code
    after a deployment.
    """
    source = settings.BASE_DIR / "static" / "js" / "sw.js"
    try:
        body = source.read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - only if static files are missing
        return HttpResponse(
            "/* service worker unavailable */",
            status=404,
            content_type="application/javascript",
        )

    response = HttpResponse(body, content_type="application/javascript")
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


def _json_object(request: HttpRequest) -> dict | None:
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _valid_key(value: object) -> bool:
    return isinstance(value, str) and bool(_SUBSCRIPTION_KEY_RE.match(value))


@login_required
@require_POST
def push_subscribe(request: HttpRequest) -> JsonResponse:
    payload = _json_object(request)
    if payload is None:
        return JsonResponse({"detail": "invalid subscription payload"}, status=400)

    endpoint = payload.get("endpoint")
    keys = payload.get("keys")
    if not isinstance(endpoint, str) or not isinstance(keys, dict):
        return JsonResponse({"detail": "invalid subscription payload"}, status=400)

    p256dh = keys.get("p256dh")
    auth = keys.get("auth")
    if not _valid_key(p256dh) or not _valid_key(auth):
        return JsonResponse({"detail": "invalid subscription keys"}, status=400)

    if len(endpoint) > _ENDPOINT_MAX_LENGTH:
        return JsonResponse({"detail": "endpoint is too long"}, status=400)

    parts = urlsplit(endpoint)
    if parts.scheme != "https" or not parts.netloc:
        return JsonResponse({"detail": "endpoint must be https"}, status=400)

    existing = PushSubscription.objects.filter(endpoint=endpoint).first()
    if existing is not None and existing.user_id != request.user.pk:
        # One endpoint belongs to exactly one account. Taking it over would let a
        # user hijack another user's delivery, so refuse instead of reassigning.
        return JsonResponse(
            {"detail": "subscription belongs to another account"}, status=403
        )

    user_agent = request.META.get("HTTP_USER_AGENT", "")[:255]

    if existing is not None:
        existing.p256dh = p256dh
        existing.auth = auth
        existing.user_agent = user_agent
        existing.is_active = True
        existing.save(
            update_fields=[
                "p256dh",
                "auth",
                "user_agent",
                "is_active",
                "updated_at",
            ]
        )
        return JsonResponse({"id": existing.pk, "created": False}, status=200)

    active_count = PushSubscription.objects.filter(
        user=request.user, is_active=True
    ).count()
    if active_count >= settings.WEBPUSH_MAX_SUBSCRIPTIONS_PER_USER:
        return JsonResponse(
            {"detail": "too many active subscriptions for this account"}, status=400
        )

    subscription = PushSubscription.objects.create(
        user=request.user,
        endpoint=endpoint,
        p256dh=p256dh,
        auth=auth,
        user_agent=user_agent,
    )
    return JsonResponse({"id": subscription.pk, "created": True}, status=201)


@login_required
@require_POST
def push_unsubscribe(request: HttpRequest) -> HttpResponse:
    """Deactivate the requesting user's subscription for one endpoint.

    Accepts JSON (used by `push.js`) and form posts (used without JavaScript).
    """
    content_type = (request.content_type or "").lower()
    if content_type == "application/json":
        payload = _json_object(request)
        if payload is None:
            return JsonResponse({"detail": "invalid payload"}, status=400)
        endpoint = payload.get("endpoint", "")
    else:
        endpoint = request.POST.get("endpoint", "")

    if not isinstance(endpoint, str) or not endpoint:
        if content_type == "application/json":
            return JsonResponse({"detail": "endpoint is required"}, status=400)
        messages.error(request, "No push subscription was specified.")
        return redirect("notifications:preferences")

    # Scoped to the requesting user: this can never deactivate someone else's.
    updated = PushSubscription.objects.filter(
        user=request.user, endpoint=endpoint
    ).update(is_active=False)

    wants_json = content_type == "application/json" or "application/json" in (
        request.headers.get("Accept") or ""
    )
    if wants_json:
        return JsonResponse({"deactivated": updated})

    if updated:
        messages.success(
            request, "This browser will no longer receive push notifications."
        )
    return redirect("notifications:preferences")


# --- Channel connections ------------------------------------------------------
# Every endpoint below is authenticated, POST-only, CSRF protected, and scoped
# to `request.user`. None of them accepts a user id from the client.


@login_required
@require_POST
def telegram_connect(request: HttpRequest) -> HttpResponse:
    try:
        url, _token = create_telegram_link_token(request.user)
    except LinkError as exc:
        messages.error(request, str(exc))
    else:
        # Rendered once on the next page view, then discarded.
        request.session["telegram_connect_url"] = url
        messages.info(
            request,
            "Open the Telegram link and press Start to finish connecting.",
        )
    return redirect("notifications:preferences")


@login_required
@require_POST
def telegram_disconnect(request: HttpRequest) -> HttpResponse:
    if disconnect_telegram(request.user):
        messages.success(request, "Telegram disconnected.")
    else:
        messages.info(request, "No Telegram account was connected.")
    return redirect("notifications:preferences")


@login_required
@require_POST
def whatsapp_connect(request: HttpRequest) -> HttpResponse:
    phone_number = request.POST.get("phone_number", "")
    try:
        number, code = start_whatsapp_verification(request.user, phone_number)
        adapter = get_adapter()
    except LinkError as exc:
        messages.error(request, str(exc))
        return redirect("notifications:preferences")
    except WhatsAppConfigurationError:
        messages.error(request, "WhatsApp is not configured on this server.")
        return redirect("notifications:preferences")
    else:
        from urllib.parse import quote

        text = f"CONNECT {code}"
        request.session["whatsapp_challenge"] = {
            "number": number,
            "code": code,
            "link": f"{adapter.wa_me_url()}?text={quote(text)}",
        }
        messages.info(
            request,
            "Send the code from your phone to finish verifying the number.",
        )
    return redirect("notifications:preferences")


@login_required
@require_POST
def whatsapp_disconnect(request: HttpRequest) -> HttpResponse:
    if disconnect_whatsapp(request.user):
        messages.success(request, "WhatsApp disconnected and opt-out recorded.")
    else:
        messages.info(request, "No WhatsApp number was connected.")
    return redirect("notifications:preferences")


@login_required
@require_POST
def channel_test(request: HttpRequest, channel: str) -> HttpResponse:
    try:
        _delivery, summary = send_test_message(request.user, channel)
    except ChannelError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, summary)
    return redirect("notifications:preferences")

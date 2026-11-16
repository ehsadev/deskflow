from __future__ import annotations

from django.urls import path

from . import views, webhooks

app_name = "notifications"

urlpatterns = [
    path("", views.notification_list, name="list"),
    path("read-all/", views.mark_all_read, name="mark_all_read"),
    path("preferences/", views.preferences, name="preferences"),
    path("push/subscribe/", views.push_subscribe, name="push_subscribe"),
    path("push/unsubscribe/", views.push_unsubscribe, name="push_unsubscribe"),
    path("channels/telegram/connect/", views.telegram_connect, name="telegram_connect"),
    path(
        "channels/telegram/disconnect/",
        views.telegram_disconnect,
        name="telegram_disconnect",
    ),
    path("channels/whatsapp/connect/", views.whatsapp_connect, name="whatsapp_connect"),
    path(
        "channels/whatsapp/disconnect/",
        views.whatsapp_disconnect,
        name="whatsapp_disconnect",
    ),
    path("channels/<slug:channel>/test/", views.channel_test, name="channel_test"),
    # Provider callbacks. Authenticated by the provider secret/signature, not
    # by a session, so they are exempt from CSRF in `webhooks.py`.
    path("webhooks/telegram/", webhooks.telegram_webhook, name="telegram_webhook"),
    path("webhooks/whatsapp/", webhooks.whatsapp_webhook, name="whatsapp_webhook"),
    path("<uuid:pk>/open/", views.open_notification, name="open"),
    path("<uuid:pk>/read/", views.mark_read, name="mark_read"),
]

"""URLs for the operational administration pages.

Included in `config/urls.py` *before* `admin.site.urls`, so `/admin/ops/...`
resolves here while every other `/admin/` path still belongs to Django's admin
site. The namespace must not be `admin`: Django's own admin site owns that one.
"""

from __future__ import annotations

from django.urls import path

from . import admin_views

app_name = "admin_ops"

urlpatterns = [
    path("ops/", admin_views.overview, name="overview"),
    path("ops/channels/", admin_views.channel_health, name="channel_health"),
    path("ops/reports/tasks/", admin_views.task_report, name="task_report"),
    path("ops/reports/tickets/", admin_views.ticket_report, name="ticket_report"),
    path(
        "ops/reports/notifications/",
        admin_views.delivery_report,
        name="delivery_report",
    ),
    path(
        "ops/help/",
        admin_views.help_page,
        {"page": "index"},
        name="help_index",
    ),
    path("ops/help/<slug:page>/", admin_views.help_page, name="help_page"),
]

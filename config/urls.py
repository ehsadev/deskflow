"""Root URL configuration.

`config` owns routing only. Each domain app declares its own named URLs and is
included here, which keeps this file a table of contents rather than a place
where behaviour accumulates.
"""

from __future__ import annotations

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from apps.notifications.views import service_worker

urlpatterns = [
    # Operational administration pages. Included before the admin site so
    # `/admin/ops/...` resolves here; every other `/admin/` path falls through
    # to `admin.site.urls` unchanged.
    path("admin/", include("apps.dashboard.admin_urls", namespace="admin_ops")),
    path("admin/", admin.site.urls),
    # A service worker controls only the paths below its own URL, so it must be
    # served from the root. The source file stays in static/js/sw.js.
    path("sw.js", service_worker, name="service_worker"),
    path("", include("apps.core.urls", namespace="core")),
    path("accounts/", include("apps.accounts.urls", namespace="accounts")),
    path("", include("apps.organizations.urls", namespace="organizations")),
    path("teams/", include("apps.teams.urls", namespace="teams")),
    path("projects/", include("apps.projects.urls", namespace="projects")),
    path("tasks/", include("apps.tasks.urls", namespace="tasks")),
    path("tickets/", include("apps.tickets.urls", namespace="tickets")),
    path(
        "notifications/",
        include("apps.notifications.urls", namespace="notifications"),
    ),
    path("", include("apps.dashboard.urls", namespace="dashboard")),
    path("api/v1/", include("apps.api.urls", namespace="api-v1")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

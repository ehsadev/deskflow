from __future__ import annotations

import logging

from django.db import connection
from django.http import HttpRequest, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

logger = logging.getLogger(__name__)


@require_GET
@never_cache
def livez(request: HttpRequest) -> JsonResponse:
    """Liveness probe: the process is accepting requests, independent of the DB."""
    return JsonResponse({"status": "ok"})


@require_GET
@never_cache
def healthz(request: HttpRequest) -> JsonResponse:
    """Readiness probe: the process can reach PostgreSQL.

    Kept separate from ``livez`` so a transient database outage does not cause
    an orchestrator to kill otherwise healthy workers. The response never
    includes the exception text, which can contain connection details.
    """
    try:
        connection.ensure_connection()
    except Exception:  # pragma: no cover - depends on infrastructure
        # The probe is public: the exception text (host, driver, credentials in
        # a connection string) belongs in the server log, not the response.
        logger.exception("health check database probe failed")
        return JsonResponse(
            {"status": "error", "database": "unavailable"},
            status=503,
        )
    return JsonResponse({"status": "ok", "database": "ok"})


@require_GET
def home(request: HttpRequest):
    """Public landing page, or the dashboard for a signed-in user."""
    if request.user.is_authenticated:
        return redirect("dashboard:index")
    return render(request, "home.html")

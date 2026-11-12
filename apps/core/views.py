from __future__ import annotations

from django.db import connection
from django.http import HttpRequest, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET


@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    """Liveness/readiness probe.

    Verifies the database connection so an orchestrator does not route traffic
    to a process that cannot serve requests.
    """
    try:
        connection.ensure_connection()
    except Exception as exc:  # pragma: no cover - depends on infrastructure
        return JsonResponse(
            {"status": "error", "database": "unavailable", "detail": str(exc)},
            status=503,
        )
    return JsonResponse({"status": "ok", "database": "ok"})


@require_GET
def home(request: HttpRequest):
    """Send authenticated users to their dashboard, others to login."""
    if request.user.is_authenticated:
        return redirect("dashboard:index")
    return redirect("accounts:login")

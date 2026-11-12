from __future__ import annotations

from django.http import HttpRequest


def organization_context(request: HttpRequest) -> dict:
    """Expose the active organization and membership to every template."""
    return {
        "current_organization": getattr(request, "organization", None),
        "current_membership": getattr(request, "membership", None),
        "user_memberships": getattr(request, "memberships", []),
    }

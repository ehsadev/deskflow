"""Resolve the request's active organization.

A single query loads the user's active memberships; the session stores only the
selected organization id. The selection is re-validated on every request, so a
revoked membership cannot be smuggled in by editing the session.
"""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

from .models import Membership

SESSION_KEY = "current_organization_id"


class CurrentOrganizationMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request.memberships = []
        request.membership = None
        request.organization = None
        request.organization_role = None

        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            memberships = list(
                Membership.objects.filter(
                    user=user,
                    is_active=True,
                    organization__is_active=True,
                )
                .select_related("organization")
                .order_by("organization__name")
            )
            request.memberships = memberships

            selected_id = request.session.get(SESSION_KEY)
            selected = next(
                (m for m in memberships if str(m.organization_id) == selected_id),
                None,
            )
            if selected is None and memberships:
                selected = memberships[0]
                request.session[SESSION_KEY] = str(selected.organization_id)

            if selected is not None:
                request.membership = selected
                request.organization = selected.organization
                request.organization_role = selected.role

        return self.get_response(request)

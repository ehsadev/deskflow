"""Resolve the request's active organization.

One query loads the user's active memberships; the session stores the selected
organization id and, separately, the per-organization ``authorization_version``
map written at authentication (design §9.5). Both are re-validated on every
request, so a revoked membership cannot be smuggled in by editing the session and
a stale one cannot be reused after a conversion or a revocation.

A membership whose stored version is missing, malformed or different is not
attached at all: the tenant is treated as signed out (design §9.4, §9.5) while
every other organization the user still holds a current entry for keeps working.
Nothing is repaired here. In particular the middleware never copies the current
database value into the session — only :func:`establish_authorization_versions`,
at a real sign-in, may rebuild the map (Phase 6, migration plan §8.1).
"""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

from .models import Membership
from .session import session_authorization_version_matches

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
            session = getattr(request, "session", None)
            memberships = [
                membership
                for membership in Membership.objects.filter(
                    user=user,
                    is_active=True,
                    organization__is_active=True,
                )
                .select_related("organization")
                .order_by("organization__name")
                if session_authorization_version_matches(session, membership)
            ]
            request.memberships = memberships

            selected_id = request.session.get(SESSION_KEY)
            selected = next(
                (m for m in memberships if str(m.organization_id) == selected_id),
                None,
            )
            if selected is None and memberships:
                selected = memberships[0]
                # Selecting a usable organization is not a version repair: the
                # entry it selects is already current, and a stale tenant is not
                # in `memberships` to be selected at all.
                request.session[SESSION_KEY] = str(selected.organization_id)

            if selected is not None:
                request.membership = selected
                request.organization = selected.organization
                request.organization_role = selected.role

        response = self.get_response(request)
        if request.membership is not None and request.organization is not None:
            # §8.8 workflow coverage: one categorical line per (organization,
            # role, workflow) when the mode is ``shadow``. Read-only, never
            # raises, and no content is recorded. Wrapped after the response so
            # the resolved view name is available.
            from apps.access.observation import record_shadow_coverage

            record_shadow_coverage(request)
        return response

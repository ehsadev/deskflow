from __future__ import annotations

from django.http import HttpRequest

#: The nav entries the internal layout renders. Hidden navigation is a
#: presentation choice, never a security boundary: every route asks the gate
#: again on the server, and a direct URL is denied on its own.
NAV_KEYS = ("dashboard", "tasks", "tickets", "projects", "teams", "organization")


def navigation_for(request: HttpRequest) -> dict[str, bool]:
    """Which internal nav entries the current mode says the user may use.

    In ``legacy`` (and the shadow roll-up it preserves) the pre-Phase-6 layout is
    returned unchanged, which is what keeps the rollback visually honest. In
    ``enforce`` each entry is the same authorization question the route asks, as
    an existence check on the policy queryset, so a link is shown only when
    following it would not 404.
    """
    from apps.access.integration import (
        decision,
        visible_projects,
        visible_tasks,
        visible_teams,
    )
    from apps.access.mode import LEGACY, access_control_mode

    if access_control_mode() == LEGACY:
        return {key: True for key in NAV_KEYS}
    return {
        "dashboard": True,
        "tasks": visible_tasks(request).exists(),
        "tickets": True,
        "projects": visible_projects(request).exists(),
        "teams": visible_teams(request).exists(),
        "organization": decision(request, "organization.view"),
    }


def organization_context(request: HttpRequest) -> dict:
    """Expose the active organization, membership and permission map."""
    organization = getattr(request, "organization", None)
    membership = getattr(request, "membership", None)
    context = {
        "current_organization": organization,
        "current_membership": membership,
        "user_memberships": getattr(request, "memberships", []),
    }
    if organization is not None and membership is not None:
        from apps.access.integration import permission_map
        from apps.organizations.permissions import permissions_for

        context["permissions"] = permission_map(
            permissions_for(request), request=request
        )
        context["navigation"] = navigation_for(request)
    return context

"""API permissions.

The API must never be a weaker door than the HTML views, so it reuses the same
membership and role model rather than inventing its own rules.
"""

from __future__ import annotations

from rest_framework.permissions import BasePermission

from apps.access.integration import MEMBER, decision
from apps.organizations.models import Membership
from apps.organizations.roles import Role, role_at_least
from apps.organizations.session import session_authorization_version_matches


class IsOrganizationMember(BasePermission):
    message = "You are not a member of this organization."

    def has_permission(self, request, view) -> bool:
        organization = view.get_organization()
        if organization is None:
            return False
        membership = (
            Membership.objects.active()
            .filter(user=request.user, organization=organization)
            .first()
        )
        if membership is None:
            return False
        if membership.membership_type != "internal":
            # Every organization-scoped API route in Phase 6 is an internal
            # surface: there is no client projection yet (migration plan §8.4),
            # so an external membership is refused at the door rather than
            # filtered per endpoint.
            return False
        # The API uses the same session gate as the middleware (design §9.5):
        # a stale, missing or malformed per-organization entry is a denial, and
        # the API must not be the weaker door. Nothing is written back.
        if not session_authorization_version_matches(
            getattr(request, "session", None), membership
        ):
            return False
        request.membership = membership
        return True


class IsOrganizationAdmin(IsOrganizationMember):
    message = "This action requires an administrator role."

    def has_permission(self, request, view) -> bool:
        if not super().has_permission(request, view):
            return False
        return role_at_least(request.membership.role, Role.ADMIN)


class HasPermission(BasePermission):
    """Require a catalog code, delegated to the one authorization gate.

    Used as ``HasPermission("project.update", scope="project")``. The scope
    object comes from the view's ``get_permission_project()`` /
    ``get_permission_team()`` hook, never from request input, and a scoped code
    with no scope object denies rather than widening to the organization. The
    answer is the same ``decision()`` the HTML views ask, so the API can never
    be the weaker door (migration plan §8.2, §11).
    """

    message = "Your role does not allow this action."

    def __init__(self, code: str, scope: str = "organization", legacy: str = MEMBER):
        self.code = code
        self.scope = scope
        self.legacy = legacy

    def has_permission(self, request, view) -> bool:
        django_request = getattr(request, "_request", request)
        project = None
        team = None
        if self.scope == "project":
            project = getattr(view, "get_permission_project", lambda: None)()
            if project is None:
                return False
        elif self.scope == "team":
            team = getattr(view, "get_permission_team", lambda: None)()
            if team is None:
                return False
        return decision(
            django_request,
            self.code,
            project=project,
            team=team,
            legacy=self.legacy,
        )


class IsRecipient(BasePermission):
    """Object-level check for personal resources such as notifications."""

    def has_object_permission(self, request, view, obj) -> bool:
        return obj.recipient_id == request.user.pk

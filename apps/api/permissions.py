"""API permissions.

The API must never be a weaker door than the HTML views, so it reuses the same
membership and role model rather than inventing its own rules.
"""

from __future__ import annotations

from rest_framework.permissions import BasePermission

from apps.organizations.models import Membership
from apps.organizations.roles import Role, role_at_least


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
        request.membership = membership
        return True


class IsOrganizationAdmin(IsOrganizationMember):
    message = "This action requires an administrator role."

    def has_permission(self, request, view) -> bool:
        if not super().has_permission(request, view):
            return False
        return role_at_least(request.membership.role, Role.ADMIN)


class IsRecipient(BasePermission):
    """Object-level check for personal resources such as notifications."""

    def has_object_permission(self, request, view, obj) -> bool:
        return obj.recipient_id == request.user.pk

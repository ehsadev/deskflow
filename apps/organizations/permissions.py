"""Authorization for organization-scoped access.

Rules enforced here (never in templates alone):

* Anonymous users have no access to organization data.
* A user sees only organizations where they hold an active membership.
* Role checks compare against a ranked minimum (see `roles.py`).
* Inactive organizations deny access to everyone except superusers.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect

from .models import Membership, Organization
from .roles import Role, role_at_least


def get_membership(user: Any, organization: Organization | None) -> Membership | None:
    """Return the active membership for this user/organization pair, if any."""
    if organization is None or not user.is_authenticated:
        return None
    return (
        Membership.objects.active()
        .filter(user=user, organization=organization)
        .select_related("organization")
        .first()
    )


def user_is_member(user: Any, organization: Organization | None) -> bool:
    return get_membership(user, organization) is not None


def require_role(membership: Membership | None, minimum: str) -> Membership:
    """Assert a minimum role, returning the membership for chaining."""
    if membership is None or not membership.is_active:
        raise PermissionDenied("You are not a member of this organization.")
    if not membership.organization.is_active:
        raise PermissionDenied("This organization is inactive.")
    if not role_at_least(membership.role, minimum):
        raise PermissionDenied("Your role does not allow this action.")
    return membership


# --- View decorators ---------------------------------------------------------


def organization_required(
    view: Callable[..., HttpResponse],
) -> Callable[..., HttpResponse]:
    """Require an active organization context on the request.

    A signed-in user with no active membership is not an attacker: it is a new
    account that has not created or joined an organization yet. Sending them to
    the organization list (which offers both paths) is correct; a bare 403 there
    is a dead end. Isolation is unaffected, because until a membership exists
    there is no tenant data to scope to.
    """

    @wraps(view)
    def _wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        organization = getattr(request, "organization", None)
        membership = getattr(request, "membership", None)
        if organization is None or membership is None:
            return redirect("organizations:list")
        return view(request, *args, **kwargs)

    return _wrapped


def role_required(
    minimum: str,
) -> Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]:
    """Require at least `minimum` role in the active organization."""

    def decorator(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @wraps(view)
        def _wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            require_role(getattr(request, "membership", None), minimum)
            return view(request, *args, **kwargs)

        return _wrapped

    return decorator


def is_organization_member(user: Any, organization_id: int) -> bool:
    """Cheap membership probe for object-level API checks."""
    return (
        Membership.objects.active()
        .filter(user=user, organization_id=organization_id)
        .exists()
    )


__all__ = [
    "Role",
    "get_membership",
    "is_organization_member",
    "organization_required",
    "require_role",
    "role_required",
    "user_is_member",
]

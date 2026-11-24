"""Authorization for organization-scoped access.

Rules enforced here (never in templates alone):

* Anonymous users have no access to organization data.
* A user sees only organizations where they hold an active membership.
* Role checks compare against a ranked minimum (see `roles.py`).
* Inactive organizations deny access to everyone except superusers.

Phase 6 adds the authorization core of design §8.1 and §12 above those legacy
helpers: :class:`Context`, :func:`permissions_for`, :func:`admitted`,
:func:`project_perms`, :func:`team_perms`, :func:`can` and the design-signature
adapter :func:`has_permission`. They are one implementation — ``can()`` is the
only predicate, and the others call it or feed it — so a view, a serializer and
a template context cannot answer an authorization question differently.

Nothing in this step changes a call site: ``role_required``,
``organization_required`` and the existing service checks keep their current
behaviour until the enforcement steps migrate them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any, Final

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect

from apps.access.catalog import (
    EXTERNAL_PERMISSION_ALLOWLIST,
    INTERNAL_ONLY_PERMISSIONS,
    PERMISSIONS,
)
from apps.access.services import permission_codes_for_role, usable_role

from .models import Membership, MembershipType, Organization
from .roles import Role, role_at_least
from .session import session_authorization_version_matches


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
        if membership.membership_type == MembershipType.EXTERNAL:
            # Design §9.4: an external membership must not reach an internal
            # surface. The design redirects to a client project picker, but no
            # client entry point exists in Phase 6 (migration plan §8.4), so the
            # gate refuses explicitly instead of pointing at a missing route.
            raise PermissionDenied("This area is for internal members.")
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


def is_organization_member(user: Any, organization_id: Any) -> bool:
    """Cheap membership probe for object-level API checks."""
    return (
        Membership.objects.active()
        .filter(user=user, organization_id=organization_id)
        .exists()
    )


# --- Phase 6 authorization core (design §8.1, §12) ---------------------------

_EMPTY: Final[frozenset[str]] = frozenset()

#: ``code`` → catalog ``scope_type``. Read from the one catalog, so ``can()``
#: cannot disagree with the seeded rows about what scope a code belongs to, and
#: a code that is not in the catalog has no scope and is denied.
_PERMISSION_SCOPES: Final[dict[str, str]] = {
    code: scope_type for code, _description, _category, scope_type in PERMISSIONS
}


@dataclass(frozen=True, slots=True)
class Context:
    """The authorization state of one user in one organization.

    Built once per request by :func:`permissions_for` from what the middleware
    resolved (design §12 ``resolve``), and from nothing a caller supplies in a
    body, query string or header (§14.1). Field names map to the design
    pseudocode as ``user`` = ``U``, ``organization`` = ``O`` and ``membership``
    = ``M``.

    ``org_perms`` is ``ORG_PERMS``: the codes of ``membership.organization_role``
    when the membership is internal and that role is usable in this tenant (own
    tenant, exactly ``organization`` scope, active, never a global template —
    design §5.2). Every other case is the empty set, including an external
    membership, which holds no organization role at all (§5.5).

    There is deliberately no permission cache: the set is read once per request
    and never memoized across requests, so a role edit, a deactivation or a
    revocation applies to the next request without an invalidation step.
    """

    user: Any
    organization: Organization
    membership: Membership
    org_perms: frozenset[str]


def _active_membership(user: Any, organization: Any) -> Membership | None:
    """The caller's active membership for this pair, with its role, or ``None``."""
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    if organization is None or organization.pk is None:
        return None
    return (
        Membership.objects.filter(
            user=user,
            organization_id=organization.pk,
            is_active=True,
        )
        .select_related("organization", "organization_role")
        .first()
    )


def _build_context(*, user: Any, organization: Any, membership: Any) -> Context | None:
    """Assemble a :class:`Context`, or ``None`` when an input is unusable.

    Fails closed on every identity and tenant inconsistency: an anonymous or
    inactive user, a missing or inactive organization, a missing or inactive
    membership, and a membership that belongs to another user or another
    organization. Nothing is repaired and no membership row is written.
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    if not getattr(user, "is_active", False):
        return None
    if organization is None or organization.pk is None:
        return None
    if not getattr(organization, "is_active", False):
        return None
    if membership is None or membership.pk is None:
        return None
    if not membership.is_active:
        return None
    if membership.organization_id != organization.pk:
        return None
    if membership.user_id != user.pk:
        return None

    org_perms: frozenset[str] = _EMPTY
    if membership.membership_type == MembershipType.INTERNAL:
        role = membership.organization_role
        if usable_role(role, organization=organization, scope_type="organization"):
            org_perms = permission_codes_for_role(role)

    return Context(
        user=user,
        organization=organization,
        membership=membership,
        org_perms=org_perms,
    )


def _context_usable(ctx: Any) -> bool:
    """Whether ``ctx`` is a well-formed context for this user and tenant.

    A hand-built or stale ``Context`` is checked here rather than trusted: the
    membership must be active, the organization active, the membership must
    belong to both the user and the organization, and the user must be able to
    authenticate. Everything else is a denial, never an exception.
    """
    if not isinstance(ctx, Context):
        return False
    if ctx.user is None or ctx.organization is None or ctx.membership is None:
        return False
    if not getattr(ctx.user, "is_active", False):
        return False
    if not getattr(ctx.organization, "is_active", False):
        return False
    if not ctx.membership.is_active:
        return False
    if ctx.membership.organization_id != ctx.organization.pk:
        return False
    return ctx.membership.user_id == ctx.user.pk


def permissions_for(request: Any) -> Context | None:
    """The request's authorization context, or ``None`` (deny).

    Reads only what ``CurrentOrganizationMiddleware`` resolved for this request,
    plus the session map that middleware wrote at authentication: the active
    organization, the membership and its per-organization
    ``authorization_version`` entry (design §12 step 2). It performs no second
    tenant lookup and accepts no tenant from the request payload, so the active
    organization cannot be redirected by a body or query string (§14.1). A
    request that never passed the middleware has no membership attribute and is
    denied; that state is not repaired here.

    A membership whose session entry is missing, malformed or different is not a
    context at all. The comparison lives here as well as in the middleware and
    the API permission class because the resolver is also called with a
    hand-built request: every entry point into the one engine enforces the same
    gate, and none of them writes a version back.
    """
    membership = getattr(request, "membership", None)
    if membership is not None and not session_authorization_version_matches(
        getattr(request, "session", None), membership
    ):
        return None
    return _build_context(
        user=getattr(request, "user", None),
        organization=getattr(request, "organization", None),
        membership=membership,
    )


def context_for_membership(membership: Membership | None) -> Context | None:
    """A :class:`Context` built from an already-resolved membership.

    For a view that resolves its organization from the URL instead of from
    ``request.organization``: the caller must have proved the session's
    per-organization ``authorization_version`` entry first (that is
    ``session_authorization_version_matches``), and this function then builds
    the same context the request path would have built — same tenant checks,
    same organization permissions, nothing repaired. It is a construction
    helper, not a second resolver, and it never writes.
    """
    if membership is None:
        return None
    return _build_context(
        user=membership.user,
        organization=membership.organization,
        membership=membership,
    )


def admitted(ctx: Context | None, scope: Any) -> bool:
    """``ADMITTED(scope)`` — design §8.1, the first of the two gates.

    True for a project only when the user holds an active ``ProjectMembership``
    on it, or when ``organization.access_all_projects`` is in ``ORG_PERMS`` of
    this context's organization. The same shape for a team with
    ``TeamMembership`` and ``organization.access_all_teams``.

    Nothing else admits: not organization membership, not team membership, not
    ``ProjectTeam``, not ``Project.team``, and not a role permission. A scope
    object from another organization is refused before any membership query.

    A team is refused outright to an external membership (requirement 2.2,
    design §5.7). That member cannot hold a ``TeamMembership`` by contract, so a
    legacy or manually inserted row is ignored here instead of trusted. This is
    admission only: no row is created and no state is repaired.
    """
    if not _context_usable(ctx):
        return False
    if scope is None:
        return False

    from apps.projects.models import Project, ProjectMembership
    from apps.teams.models import Team, TeamMembership

    organization = ctx.organization
    user = ctx.user

    if isinstance(scope, Project):
        if scope.pk is None or scope.organization_id != organization.pk:
            return False
        if ProjectMembership.objects.filter(
            project_id=scope.pk, user_id=user.pk, is_active=True
        ).exists():
            return True
        return "organization.access_all_projects" in ctx.org_perms

    if isinstance(scope, Team):
        if scope.pk is None or scope.organization_id != organization.pk:
            return False
        if ctx.membership.membership_type == MembershipType.EXTERNAL:
            return False
        if TeamMembership.objects.filter(
            team_id=scope.pk, user_id=user.pk, is_active=True
        ).exists():
            return True
        return "organization.access_all_teams" in ctx.org_perms

    return False


def project_perms(ctx: Context | None, project: Any) -> frozenset[str]:
    """``PROJECT_PERMS(P)`` — design §8.1.

    The union of the permissions of the user's active ``ProjectMembership`` on
    ``project``, with each role admitted only through ``usable_role()`` (own
    tenant, exactly ``project`` scope, active, never a template).

    Empty for a missing or foreign project, an inactive membership, a project
    the user is not admitted to — admission precedes the permission lookup, so
    a project role cannot admit anyone on its own — and, for an external
    membership, anything outside ``EXTERNAL_PERMISSION_ALLOWLIST``.
    """
    if not _context_usable(ctx):
        return _EMPTY
    if project is None or getattr(project, "pk", None) is None:
        return _EMPTY
    if project.organization_id != ctx.organization.pk:
        return _EMPTY
    if not admitted(ctx, project):
        return _EMPTY

    from apps.projects.models import ProjectMembership

    perms: set[str] = set()
    assignments = ProjectMembership.objects.filter(
        project_id=project.pk, user_id=ctx.user.pk, is_active=True
    ).select_related("role")
    for assignment in assignments:
        if usable_role(
            assignment.role, organization=ctx.organization, scope_type="project"
        ):
            perms |= permission_codes_for_role(assignment.role)

    if ctx.membership.membership_type == MembershipType.EXTERNAL:
        perms &= EXTERNAL_PERMISSION_ALLOWLIST
    return frozenset(perms)


def team_perms(ctx: Context | None, team: Any) -> frozenset[str]:
    """``TEAM_PERMS(T)`` — design §8.1.

    The union of the permissions of the user's active ``TeamMembership`` on
    ``team``, with each role admitted only through ``usable_role()``.

    Empty for an external membership before any lookup (requirement 2.2: a
    client can never climb into access through a team), and for a missing or
    foreign team, an inactive membership, or a team the user is not admitted to.
    """
    if not _context_usable(ctx):
        return _EMPTY
    if ctx.membership.membership_type == MembershipType.EXTERNAL:
        return _EMPTY
    if team is None or getattr(team, "pk", None) is None:
        return _EMPTY
    if team.organization_id != ctx.organization.pk:
        return _EMPTY
    if not admitted(ctx, team):
        return _EMPTY

    from apps.teams.models import TeamMembership

    perms: set[str] = set()
    assignments = TeamMembership.objects.filter(
        team_id=team.pk, user_id=ctx.user.pk, is_active=True
    ).select_related("role")
    for assignment in assignments:
        if usable_role(
            assignment.role, organization=ctx.organization, scope_type="team"
        ):
            perms |= permission_codes_for_role(assignment.role)
    return frozenset(perms)


def can(
    ctx: Context | None,
    code: str,
    *,
    project: Any = None,
    team: Any = None,
    obj: Any = None,
) -> bool:
    """The canonical permission predicate — design §12, fail-closed.

    True only when every gate passes, in this order: a usable context and a
    catalog code; the internal-only classification for an external membership;
    the object's tenant; the scope argument the code requires (exactly one, and
    the scope object proved to be in this tenant); admission; the resolved
    permission; and, for an external membership, the external allowlist.

    Any invalid argument is a denial, not an exception: ``None``, a dict, a
    request, an unknown code, an unhashable code, a missing or foreign scope
    object, an object belonging to another project/team, and the wrong scope
    argument for the code all return ``False``. ``org_perms`` may satisfy a
    project- or team-scoped code — an organization administrator needs no
    ``ProjectMembership`` — but only after the scope object and ``obj`` have
    been proved to belong to this tenant and to each other *and* admission has
    succeeded. Scope reach decides *what* an actor may do; it never opens a
    project or team by itself (design §5.4, §8.1). An organization role holding
    ``project.view`` without ``organization.access_all_projects`` therefore
    reaches nothing until a scope row admits the actor.
    """
    if not _context_usable(ctx):
        return False

    try:
        scope = _PERMISSION_SCOPES.get(code)
    except TypeError:
        # An unhashable code is a caller bug, and a bug is never an allow.
        return False
    if scope is None:
        return False

    organization = ctx.organization
    external = ctx.membership.membership_type == MembershipType.EXTERNAL

    if external and code in INTERNAL_ONLY_PERMISSIONS:
        return False

    if obj is not None and getattr(obj, "organization_id", None) != organization.pk:
        return False

    if scope == "project":
        if team is not None or project is None:
            return False
        if getattr(project, "pk", None) is None:
            return False
        if project.organization_id != organization.pk:
            return False
        if obj is not None and getattr(obj, "project_id", None) != project.pk:
            return False
        # Admission is its own gate, evaluated before any permission is read
        # (design §8.1): organization reach never substitutes for it.
        if not admitted(ctx, project):
            return False
        allowed = code in ctx.org_perms or code in project_perms(ctx, project)
    elif scope == "team":
        if project is not None or team is None:
            return False
        if getattr(team, "pk", None) is None:
            return False
        if team.organization_id != organization.pk:
            return False
        if obj is not None and getattr(obj, "team_id", None) != team.pk:
            return False
        # The same gate for a team; ``admitted()`` also refuses an external
        # membership here, before any ``TeamMembership`` lookup.
        if not admitted(ctx, team):
            return False
        allowed = code in ctx.org_perms or code in team_perms(ctx, team)
    elif scope == "organization":
        if project is not None or team is not None:
            return False
        allowed = code in ctx.org_perms
    else:
        # A catalog entry with an unknown scope: deny (design §12 step 8).
        return False

    if allowed and external and code not in EXTERNAL_PERMISSION_ALLOWLIST:
        return False
    return allowed


def has_permission(
    user: Any,
    code: str,
    organization: Any,
    *,
    project: Any = None,
    team: Any = None,
    obj: Any = None,
) -> bool:
    """Design §12's entry point: resolve ``user`` in ``organization``, then ask.

    A convenience adapter over the one engine, so a caller without a request
    cannot answer differently from a request path: it loads the active
    membership (one query with its role), builds the same :class:`Context` and
    delegates to :func:`can`. The organization must come from the caller's
    already-authorized context, never from request input.

    There is no session to compare here, so this adapter answers from the
    membership row alone. Request paths use :func:`permissions_for`, which also
    enforces the per-organization ``authorization_version`` entry; a service
    called from such a path has already passed that gate.
    """
    ctx = _build_context(
        user=user,
        organization=organization,
        membership=_active_membership(user, organization),
    )
    return can(ctx, code, project=project, team=team, obj=obj)


__all__ = [
    "Context",
    "Role",
    "admitted",
    "can",
    "context_for_membership",
    "get_membership",
    "has_permission",
    "is_organization_member",
    "organization_required",
    "permissions_for",
    "project_perms",
    "require_role",
    "role_required",
    "team_perms",
    "user_is_member",
]

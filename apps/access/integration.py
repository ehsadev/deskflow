"""One authorization gate for HTML, API and template context.

Every converted call site asks this module, never ``can()`` directly, for three
reasons:

* the ``ACCESS_CONTROL_MODE`` switch is honoured in exactly one place, so no
  call site can accidentally enforce while the deployment is still in
  ``legacy``;
* the legacy decision stays computable after conversion (migration plan §8.2,
  §8.8), which is what makes ``legacy`` a real rollback and what Shadow Mode
  compares against;
* HTML and DRF ask the same predicate, so the two doors cannot disagree.

The new decision is always ``can()`` — this module adds no authorization rule of
its own. The legacy decision reproduces the pre-Phase-6 behaviour from the
legacy role projection:

``MEMBER``
    An active organization membership, which is all ``organization_required``
    ever required.

``ADMIN``
    ``role_at_least(membership.role, Role.ADMIN)`` — the legacy rank check.
    A custom role projects to ``None`` and is therefore denied, exactly as it
    was before Phase 6.

``ADMIN_OR_TEAM_MANAGER``
    The same, or an active ``TeamMembership`` whose role key is
    ``team_manager``: the old ``can_manage_team`` predicate.

``OWNER``
    The legacy owner projection.

Modes:
    ``legacy``  → the legacy decision;
    ``shadow``  → the legacy decision (the comparison record is Stage 12's);
    ``enforce`` → the resolver decision.

A ``PermissionDenied`` is the HTML answer. Object routes that must not confirm
existence use the policy queryset and raise ``Http404`` before asking this gate.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import wraps
from typing import Any, Final

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404

from .build_identity import deployed_commit, observed_at
from .catalog import PERMISSIONS
from .mode import ENFORCE, LEGACY, access_control_mode

logger = logging.getLogger("apps.access.shadow")

#: ``code`` → the scope its catalog entry declares. Read once from the one
#: catalog so a template name can never ask a project code about a team.
_SCOPES: Final[dict[str, str]] = {
    code: scope_type for code, _description, _category, scope_type in PERMISSIONS
}

#: The legacy rules a converted call site may name. Each one is the predicate
#: the pre-Phase-6 code used at that call site, never a new interpretation.
MEMBER: Final = "member"
ADMIN: Final = "admin"
ADMIN_OR_TEAM_MANAGER: Final = "admin_or_team_manager"
OWNER: Final = "owner"

_LEGACY_RULES: Final[frozenset[str]] = frozenset(
    {MEMBER, ADMIN, ADMIN_OR_TEAM_MANAGER, OWNER}
)


def _workflow(request: Any) -> str:
    """The matched view name, or ``-`` when the request has no router match."""
    from .observation import workflow_name

    return workflow_name(request)


def _legacy_membership(request: Any):
    membership = getattr(request, "membership", None)
    if membership is None or not getattr(membership, "is_active", False):
        return None
    return membership


def legacy_decision_for_membership(
    membership: Any, rule: str, *, team: Any = None
) -> bool:
    """The pre-Phase-6 answer for one call site, or ``False``.

    An unknown rule is a code defect, not a user outcome, so it denies rather
    than guessing.
    """
    from apps.organizations.roles import Role, role_at_least

    if membership is None or not getattr(membership, "is_active", False):
        return False
    if rule not in _LEGACY_RULES:
        return False
    if rule == MEMBER:
        return True
    if rule == ADMIN:
        return role_at_least(membership.role, Role.ADMIN)
    if rule == OWNER:
        return membership.role == Role.OWNER
    # ADMIN_OR_TEAM_MANAGER
    if role_at_least(membership.role, Role.ADMIN):
        return True
    if team is None or getattr(team, "pk", None) is None:
        return False
    from apps.teams.models import TeamMembership

    return TeamMembership.objects.filter(
        team=team,
        user_id=membership.user_id,
        role__key="team_manager",
        is_active=True,
    ).exists()


def legacy_decision(request: Any, rule: str, *, team: Any = None) -> bool:
    """The pre-Phase-6 answer for this request's active membership."""
    return legacy_decision_for_membership(_legacy_membership(request), rule, team=team)


def decision_for_membership(
    membership: Any, code: str, *, team: Any = None, legacy: str = MEMBER
) -> bool:
    """The effective answer for a membership resolved from the URL.

    Organization pages resolve their organization from the slug rather than
    from ``request.organization``, so they cannot ask :func:`decision` (which
    reads the active membership). The caller has already proved the session
    entry for this membership; this function then applies the same mode switch
    to a context built from it. No session is re-read and nothing is repaired.
    """
    if membership is None:
        return False
    mode = access_control_mode()
    if mode == LEGACY:
        return legacy_decision_for_membership(membership, legacy, team=team)
    from apps.organizations.permissions import can, context_for_membership

    resolved = can(context_for_membership(membership), code, team=team)
    if mode == ENFORCE:
        return resolved
    return legacy_decision_for_membership(membership, legacy, team=team)


def new_decision(
    request: Any,
    code: str,
    *,
    project: Any = None,
    team: Any = None,
    obj: Any = None,
) -> bool:
    """The canonical resolver's answer for this request, fail-closed."""
    from apps.organizations.permissions import can, permissions_for

    return can(permissions_for(request), code, project=project, team=team, obj=obj)


def _object_id(*candidates: Any) -> str:
    """The first usable identifier, as a string. Never any object content."""
    for candidate in candidates:
        value = getattr(candidate, "pk", None)
        if value is not None:
            return str(value)
    return "-"


def record_shadow_denial(
    request: Any,
    code: str,
    *,
    resolved: bool,
    legacy_allowed: bool,
    legacy_rule: str,
    project: Any = None,
    team: Any = None,
    obj: Any = None,
) -> None:
    """Log one safe Shadow Mode record for a denial the new policy makes.

    The record carries identifiers, the permission code, the §8.8 denial class,
    the deployed commit from the runtime build identity and a UTC timestamp
    generated here at emission time. It never contains a task title, a comment
    body, an email, a token, a role name or any other object content (design
    §8.8, migration plan §8.1). Nothing is written to the database and nothing
    changes the response: a logging failure is swallowed, because losing one
    evidence line must never turn into a different authorization answer.

    The class is advisory evidence, not a second decision: classification is
    read-only and any failure is recorded as ``unclassified`` so a denial that
    could not be explained stays visible instead of being dropped.
    """
    classification = "unclassified"
    try:
        from .observation import classify_denial

        classification = classify_denial(
            request,
            code,
            legacy_allowed=legacy_allowed,
            project=project,
            team=team,
            obj=obj,
        )
    except Exception:  # pragma: no cover - classify_denial never raises
        classification = "unclassified"

    user = getattr(request, "user", None)
    organization = getattr(request, "organization", None)
    try:
        logger.warning(
            "authorization_shadow code=%s legacy=%s new=%s user_id=%s "
            "organization_id=%s object_id=%s legacy_rule=%s workflow=%s "
            "classification=%s deployed_commit=%s observed_at=%s",
            code,
            "allow" if legacy_allowed else "deny",
            "allow" if resolved else "deny",
            _object_id(user),
            _object_id(organization),
            _object_id(obj, project, team),
            legacy_rule,
            _workflow(request),
            classification,
            deployed_commit() or "-",
            observed_at(),
        )
    except Exception:
        # Evidence is diagnostic. A broken handler must not change the answer
        # the caller already computed, nor raise out of the request path.
        return


def decision(
    request: Any,
    code: str,
    *,
    project: Any = None,
    team: Any = None,
    obj: Any = None,
    legacy: str = MEMBER,
    record_denial: bool = True,
) -> bool:
    """The effective answer for this request under the current mode.

    ``shadow`` computes both answers and returns the legacy one, so no user sees
    a change; every denial the new policy makes is recorded as one safe line.
    ``record_denial=False`` is for presentation-only calls (the template map),
    which ask about many codes per page and would otherwise be the loudest
    source of the log.
    """
    mode = access_control_mode()
    if mode == LEGACY:
        return legacy_decision(request, legacy, team=team)
    resolved = new_decision(request, code, project=project, team=team, obj=obj)
    if mode == ENFORCE:
        return resolved
    if project is not None or team is not None:
        # A project- or team-scoped question is where the actor's assignment role
        # is exercised, so the §8.8 coverage record is written from here. It is
        # categorical, deduplicated and read-only; the response is unaffected.
        from .observation import record_shadow_coverage

        record_shadow_coverage(request, project=project, team=team)
    legacy_allowed = legacy_decision(request, legacy, team=team)
    if record_denial and not resolved:
        record_shadow_denial(
            request,
            code,
            resolved=resolved,
            legacy_allowed=legacy_allowed,
            legacy_rule=legacy,
            project=project,
            team=team,
            obj=obj,
        )
    return legacy_allowed


def require(
    request: Any,
    code: str,
    *,
    project: Any = None,
    team: Any = None,
    obj: Any = None,
    legacy: str = MEMBER,
    message: str = "Your role does not allow this action.",
) -> None:
    """Raise ``PermissionDenied`` unless the effective decision allows."""
    if not decision(request, code, project=project, team=team, obj=obj, legacy=legacy):
        raise PermissionDenied(message)


def permission_required(
    code: str,
    *,
    scope: str = "organization",
    object_kwarg: str | None = None,
    legacy: str = MEMBER,
    message: str = "Your role does not allow this action.",
) -> Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]:
    """Require ``code`` on the scope object named by a URL keyword.

    ``scope="organization"`` asks about no object; ``"project"`` and ``"team"``
    resolve ``object_kwarg`` **inside the active organization**, so a foreign
    identifier is a 404 rather than a 403 that confirms it exists (design
    §14.1). A project- or team-scoped decorator without ``object_kwarg`` is a
    programming error and raises ``ImproperlyConfigured``.
    """
    if scope in {"project", "team"} and not object_kwarg:
        raise ImproperlyConfigured(
            "permission_required(scope=...) needs object_kwarg to resolve the scope object."
        )

    def decorator(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @wraps(view)
        def _wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if not getattr(request.user, "is_authenticated", False):
                return redirect_to_login(request.get_full_path())
            project = None
            team = None
            if scope in {"project", "team"}:
                organization = getattr(request, "organization", None)
                if organization is None:
                    raise Http404("No such object in this organization.")
                value = kwargs.get(object_kwarg)
                if scope == "project":
                    from apps.projects.models import Project

                    project = get_object_or_404(
                        Project, pk=value, organization=organization
                    )
                else:
                    from apps.teams.models import Team

                    team = get_object_or_404(Team, pk=value, organization=organization)
            require(
                request,
                code,
                project=project,
                team=team,
                legacy=legacy,
                message=message,
            )
            return view(request, *args, **kwargs)

        return _wrapped

    return decorator


#: Template-facing names for the codes the internal pages render. The mapping is
#: explicit so a template cannot reach for a code that the page never asked
#: about, and the value is always the gate's answer — never a role comparison.
TEMPLATE_CODES: Final[dict[str, str]] = {
    "organization_view": "organization.view",
    "organization_view_members": "organization.view_members",
    "organization_manage_members": "organization.manage_members",
    "organization_manage_roles": "organization.manage_roles",
    "organization_transfer_ownership": "organization.transfer_ownership",
    "organization_manage_projects": "organization.manage_projects",
    "organization_manage_teams": "organization.manage_teams",
    "project_view": "project.view",
    "project_view_members": "project.view_members",
    "project_update": "project.update",
    "project_manage_members": "project.manage_members",
    "project_manage_teams": "project.manage_teams",
    "project_change_status": "project.change_status",
    "task_view": "task.view",
    "task_create": "task.create",
    "task_update": "task.update",
    "task_assign": "task.assign",
    "task_change_status": "task.change_status",
    "task_delete": "task.delete",
    "comment_view": "comment.view",
    "comment_create": "comment.create",
    "activity_view": "activity.view",
    "visibility_publish": "visibility.publish",
    "visibility_unpublish": "visibility.unpublish",
    "team_view": "team.view",
    "team_update": "team.update",
    "team_manage_members": "team.manage_members",
    "team_delete": "team.delete",
}

#: The legacy rule each template-facing code uses when the mode is ``legacy``,
#: so a converted template renders exactly the controls it rendered before.
_LEGACY_TEMPLATE_RULES: Final[dict[str, str]] = {
    "organization.view": MEMBER,
    "organization.view_members": MEMBER,
    "organization.manage_members": ADMIN,
    "organization.manage_roles": ADMIN,
    "organization.transfer_ownership": OWNER,
    "organization.manage_projects": ADMIN,
    "organization.manage_teams": ADMIN,
    "project.view": MEMBER,
    "project.view_members": MEMBER,
    "project.update": ADMIN,
    "project.manage_members": ADMIN,
    "project.manage_teams": ADMIN,
    "project.change_status": ADMIN,
    "task.view": MEMBER,
    "task.create": MEMBER,
    "task.update": MEMBER,
    "task.assign": MEMBER,
    "task.change_status": MEMBER,
    "task.delete": ADMIN,
    "comment.view": MEMBER,
    "comment.create": MEMBER,
    "activity.view": MEMBER,
    "visibility.publish": ADMIN,
    "visibility.unpublish": ADMIN,
    "team.view": MEMBER,
    "team.update": ADMIN,
    "team.manage_members": ADMIN_OR_TEAM_MANAGER,
    "team.delete": ADMIN,
}


def permission_map(
    context: Any = None,
    *,
    project: Any = None,
    team: Any = None,
    request: Any = None,
    membership: Any = None,
) -> dict[str, bool]:
    """Render-time answers for the internal templates, keyed template-safely.

    A hidden control is presentation, never a security boundary: every route
    asks :func:`decision` again on the server. The map is computed through the
    same gate, so in ``legacy`` mode it reports the legacy answer and the page
    looks exactly as it did before Phase 6; in ``enforce`` it reports the
    resolver's answer.

    ``context`` is accepted for the design's signature. ``request`` is what the
    legacy arm needs; when it is absent the map answers from the resolver only.
    """
    answers: dict[str, bool] = {}
    for name, code in TEMPLATE_CODES.items():
        scope = _scope_of(code)
        scope_project = project if scope == "project" else None
        scope_team = team if scope == "team" else None
        if membership is not None:
            answers[name] = decision_for_membership(
                membership,
                code,
                team=scope_team,
                legacy=_LEGACY_TEMPLATE_RULES[code],
            )
            continue
        if request is None:
            from apps.organizations.permissions import can

            answers[name] = can(context, code, project=scope_project, team=scope_team)
            continue
        answers[name] = decision(
            request,
            code,
            project=scope_project,
            team=scope_team,
            legacy=_LEGACY_TEMPLATE_RULES[code],
            record_denial=False,
        )
    return answers


def _scope_of(code: str) -> str:
    return _SCOPES.get(code, "organization")


# --- Mode-aware querysets -----------------------------------------------------
#
# A list is an authorization surface, so it follows the same switch as a single
# decision: in `legacy` and `shadow` the pre-Phase-6 tenant filter is returned
# (no user-visible change), and only `enforce` applies the policy. The policy
# itself is never consulted in the other two modes, which is what keeps the
# rollback honest.


def _enforcing() -> bool:
    return access_control_mode() == ENFORCE


def _legacy_tenant_queryset(queryset: Any, request: Any) -> Any:
    organization = getattr(request, "organization", None)
    if organization is None:
        return queryset.none()
    return queryset.filter(organization=organization)


def visible_tasks(request: Any, queryset: Any = None) -> Any:
    """The task queryset this request may list, under the current mode."""
    from apps.tasks.models import Task

    queryset = Task.objects.all() if queryset is None else queryset
    if not _enforcing():
        return _legacy_tenant_queryset(queryset, request)
    from .policies import apply_task_policy
    from apps.organizations.permissions import permissions_for

    return apply_task_policy(queryset, permissions_for(request))


def visible_projects(request: Any, queryset: Any = None) -> Any:
    """The project queryset this request may list, under the current mode."""
    from apps.projects.models import Project

    queryset = Project.objects.all() if queryset is None else queryset
    if not _enforcing():
        return _legacy_tenant_queryset(queryset, request)
    from .policies import apply_project_policy
    from apps.organizations.permissions import permissions_for

    return apply_project_policy(queryset, permissions_for(request))


def visible_teams(request: Any, queryset: Any = None) -> Any:
    """The team queryset this request may list, under the current mode."""
    from apps.teams.models import Team

    queryset = Team.objects.all() if queryset is None else queryset
    if not _enforcing():
        return _legacy_tenant_queryset(queryset, request)
    from .policies import apply_team_policy
    from apps.organizations.permissions import permissions_for

    return apply_team_policy(queryset, permissions_for(request))


def visible_comments(request: Any, queryset: Any = None, *, task: Any = None) -> Any:
    """The comment queryset for one task (or the tenant), under the mode."""
    from apps.activity.models import Comment

    queryset = Comment.objects.all() if queryset is None else queryset
    if not _enforcing():
        scoped = _legacy_tenant_queryset(queryset, request)
        return scoped.filter(task=task) if task is not None else scoped
    from .policies import apply_comment_policy
    from apps.organizations.permissions import permissions_for

    return apply_comment_policy(queryset, permissions_for(request), task=task)


def visible_activities(request: Any, queryset: Any = None, *, task: Any = None) -> Any:
    """The activity queryset for one task (or the tenant), under the mode."""
    from apps.activity.models import Activity

    queryset = Activity.objects.all() if queryset is None else queryset
    if not _enforcing():
        scoped = _legacy_tenant_queryset(queryset, request)
        return scoped.filter(task=task) if task is not None else scoped
    from .policies import apply_activity_policy
    from apps.organizations.permissions import permissions_for

    return apply_activity_policy(queryset, permissions_for(request), task=task)


__all__ = [
    "ADMIN",
    "ADMIN_OR_TEAM_MANAGER",
    "MEMBER",
    "OWNER",
    "TEMPLATE_CODES",
    "decision",
    "decision_for_membership",
    "legacy_decision",
    "legacy_decision_for_membership",
    "new_decision",
    "permission_map",
    "permission_required",
    "record_shadow_denial",
    "require",
    "visible_activities",
    "visible_comments",
    "visible_projects",
    "visible_tasks",
    "visible_teams",
]

"""Canonical query-level authorization policies (design §8.3, §12).

``can()`` answers one object. A list, a search, an aggregate or an export must
never load rows and discard them in Python, so the same rules are expressed here
as database filters. These querysets implement the ``visible_to`` pseudocode of
design §12 exactly:

* the tenant filter is applied **first**, so nothing reaches across tenants;
* admission is ``ADMITTED(scope)`` from §8.1 — an active membership row, or the
  explicit ``organization.access_all_*`` grant — and it is the only admission
  input (no ``ProjectTeam``, ``Project.team`` or team membership for a project);
* an external membership sees only published client content inside an admitted
  project;
* an ordinary admitted internal member sees ``internal``/``project`` visibility
  plus published ``client`` rows; the organization grant sees every visibility.

The module deliberately imports no model and no `apps.organizations` symbol at
module import time (design §13.1): model querysets call these helpers, so a
module-import cycle would make `apps.access` unusable from `apps.tasks.models`.
The context is accepted structurally and validated here, and every function
fails closed: an unusable context, a missing or foreign scope object yields
``.none()``, never the unfiltered manager.

This is a read path only. Nothing here creates a membership, repairs a role or
writes an authorization-version entry.
"""

from __future__ import annotations

from typing import Any

from django.db.models import Q, QuerySet

ACCESS_ALL_PROJECTS = "organization.access_all_projects"
ACCESS_ALL_TEAMS = "organization.access_all_teams"

#: Visibility values an ordinary admitted internal member may see without
#: publication (design §8.3 branch 4). ``client`` additionally requires
#: ``published_at``; the two are OR-ed by the caller.
INTERNAL_VISIBILITIES: tuple[str, str] = ("internal", "project")


def _usable_context(ctx: Any) -> Any | None:
    """Return ``ctx`` when it is a well-formed resolved context, else ``None``.

    The same identity and tenant invariants ``can()`` enforces, checked
    structurally because this module cannot import the ``Context`` class without
    creating a cycle. A hand-built, stale or foreign context is a denial for the
    whole queryset rather than an exception.
    """
    if ctx is None:
        return None
    organization = getattr(ctx, "organization", None)
    membership = getattr(ctx, "membership", None)
    user = getattr(ctx, "user", None)
    org_perms = getattr(ctx, "org_perms", None)
    if organization is None or getattr(organization, "pk", None) is None:
        return None
    if not getattr(organization, "is_active", False):
        return None
    if membership is None or not getattr(membership, "is_active", False):
        return None
    if getattr(membership, "organization_id", None) != organization.pk:
        return None
    if user is None or getattr(user, "pk", None) is None:
        return None
    if not getattr(user, "is_active", False):
        return None
    if getattr(membership, "user_id", None) != user.pk:
        return None
    if not isinstance(org_perms, (set, frozenset)):
        return None
    return ctx


def _is_external(ctx: Any) -> bool:
    return getattr(ctx.membership, "membership_type", None) == "external"


def _has(ctx: Any, code: str) -> bool:
    return code in ctx.org_perms


def admitted_projects(ctx: Any) -> QuerySet:
    """``ADMITTED(P)`` as a query of project ids, tenant-scoped (design §8.1).

    An external membership never reaches the organization grant: its
    ``org_perms`` is empty by construction, and the membership-row arm is used
    even if a malformed context claimed otherwise.
    """
    from apps.projects.models import Project, ProjectMembership

    organization = ctx.organization
    if _has(ctx, ACCESS_ALL_PROJECTS) and not _is_external(ctx):
        return Project.objects.filter(organization_id=organization.pk).values("pk")
    return ProjectMembership.objects.filter(
        user_id=ctx.user.pk,
        is_active=True,
        project__organization_id=organization.pk,
    ).values("project_id")


def admitted_teams(ctx: Any) -> QuerySet:
    """``ADMITTED(T)`` as a query of team ids, tenant-scoped (design §8.1).

    An external membership holds no team assignment by contract (§5.7), so the
    query is empty for it before any row is read.
    """
    from apps.teams.models import Team, TeamMembership

    organization = ctx.organization
    if _is_external(ctx):
        return Team.objects.none().values("pk")
    if _has(ctx, ACCESS_ALL_TEAMS):
        return Team.objects.filter(organization_id=organization.pk).values("pk")
    return TeamMembership.objects.filter(
        user_id=ctx.user.pk,
        is_active=True,
        team__organization_id=organization.pk,
    ).values("team_id")


def apply_project_policy(queryset: QuerySet, ctx: Any) -> QuerySet:
    """Project rows the viewer may see: the tenant, then admission."""
    ctx = _usable_context(ctx)
    if ctx is None:
        return queryset.none()
    return queryset.filter(organization_id=ctx.organization.pk).filter(
        pk__in=admitted_projects(ctx).order_by()
    )


def apply_task_policy(queryset: QuerySet, ctx: Any, *, project: Any = None) -> QuerySet:
    """Task rows the viewer may see (design §8.3, §12 ``visible_to``)."""
    from apps.tasks.models import TaskVisibility

    ctx = _usable_context(ctx)
    if ctx is None:
        return queryset.none()
    queryset = queryset.filter(organization_id=ctx.organization.pk)
    if project is not None:
        if getattr(project, "pk", None) is None:
            return queryset.none()
        if project.organization_id != ctx.organization.pk:
            return queryset.none()
        queryset = queryset.filter(project_id=project.pk)

    admitted = admitted_projects(ctx).order_by()
    if _is_external(ctx):
        return queryset.filter(
            project_id__in=admitted,
            visibility=TaskVisibility.CLIENT,
            published_at__isnull=False,
        )
    if _has(ctx, ACCESS_ALL_PROJECTS):
        return queryset.filter(project_id__in=admitted)
    return queryset.filter(project_id__in=admitted).filter(
        Q(visibility__in=INTERNAL_VISIBILITIES) | Q(published_at__isnull=False)
    )


def apply_team_policy(queryset: QuerySet, ctx: Any) -> QuerySet:
    """Team rows the viewer is admitted to (design §8.1, ``ADMITTED(T)``)."""
    ctx = _usable_context(ctx)
    if ctx is None:
        return queryset.none()
    return queryset.filter(organization_id=ctx.organization.pk).filter(
        pk__in=admitted_teams(ctx).order_by()
    )


def _visible_task_ids(ctx: Any) -> QuerySet:
    """The ids of tasks this context may see, through the task policy itself."""
    from apps.tasks.models import Task

    return apply_task_policy(Task.objects.all(), ctx).values("pk").order_by()


def apply_comment_policy(queryset: QuerySet, ctx: Any, *, task: Any = None) -> QuerySet:
    """Comment rows the viewer may see (design §10 visibility matrix).

    Internal members see ticket comments and the comments of every task the task
    policy admits. An external membership sees only published client comments on
    tasks it may see, and never a ticket comment: tickets are internal-only.
    """
    ctx = _usable_context(ctx)
    if ctx is None:
        return queryset.none()
    queryset = queryset.filter(organization_id=ctx.organization.pk)
    if task is not None:
        if getattr(task, "pk", None) is None:
            return queryset.none()
        if task.organization_id != ctx.organization.pk:
            return queryset.none()
        queryset = queryset.filter(task_id=task.pk)

    visible_tasks = _visible_task_ids(ctx)
    if _is_external(ctx):
        return queryset.filter(
            task_id__in=visible_tasks,
            visibility="client",
            published_at__isnull=False,
        )
    return queryset.filter(Q(task__isnull=True) | Q(task_id__in=visible_tasks))


def apply_activity_policy(
    queryset: QuerySet, ctx: Any, *, task: Any = None
) -> QuerySet:
    """Activity rows the viewer may see (design §10, §8.3).

    Internal members see the ledger of every task they may see plus non-task
    (ticket/project) rows. An external membership sees only ``is_client_visible``
    rows on tasks it may see; ``metadata`` and ``summary`` are a render-time
    concern and are never selected here.
    """
    ctx = _usable_context(ctx)
    if ctx is None:
        return queryset.none()
    queryset = queryset.filter(organization_id=ctx.organization.pk)
    if task is not None:
        if getattr(task, "pk", None) is None:
            return queryset.none()
        if task.organization_id != ctx.organization.pk:
            return queryset.none()
        queryset = queryset.filter(task_id=task.pk)

    visible_tasks = _visible_task_ids(ctx)
    if _is_external(ctx):
        return queryset.filter(task_id__in=visible_tasks, is_client_visible=True)
    return queryset.filter(Q(task__isnull=True) | Q(task_id__in=visible_tasks))


def users_admitted_to_project(project: Any) -> QuerySet:
    """Users who hold an admission path to ``project``, tenant-checked.

    Used for the assignee picker: assigning work to somebody who cannot see the
    project would hand them a task they cannot open. The two arms are exactly
    ``ADMITTED(P)`` — an active ``ProjectMembership``, or the explicit
    ``organization.access_all_projects`` grant held through an active internal
    membership of the project's organization. No ``ProjectTeam`` or team role
    appears here.
    """
    from django.contrib.auth import get_user_model
    from django.db.models import Q

    User = get_user_model()
    return User.objects.filter(
        Q(
            project_memberships__project_id=project.pk,
            project_memberships__is_active=True,
        )
        | Q(
            memberships__organization_id=project.organization_id,
            memberships__is_active=True,
            memberships__membership_type="internal",
            memberships__organization_role__permission_links__permission_id=ACCESS_ALL_PROJECTS,
        )
    ).distinct()


__all__ = [
    "admitted_projects",
    "admitted_teams",
    "apply_activity_policy",
    "apply_comment_policy",
    "apply_project_policy",
    "apply_task_policy",
    "apply_team_policy",
    "users_admitted_to_project",
]

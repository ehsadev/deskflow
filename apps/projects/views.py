from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.access.integration import (
    ADMIN,
    MEMBER,
    decision,
    permission_map,
    permission_required,
    require,
    visible_projects,
)
from apps.access.services import role_instance_for_key
from apps.organizations.permissions import organization_required, permissions_for
from apps.teams.models import Team

from .forms import ProjectForm, ProjectMemberForm
from .models import Project, ProjectStatus, ProjectTeam
from .services import add_project_member, disconnect_team_from_project


@organization_required
def project_list(request: HttpRequest) -> HttpResponse:
    projects = (
        visible_projects(request)
        .select_related("team")
        .annotate(
            task_count=Count("tasks", distinct=True),
            open_task_count=Count(
                "tasks",
                filter=~Q(tasks__status__in=["done", "cancelled"]),
                distinct=True,
            ),
        )
    )

    status = request.GET.get("status", "")
    if status in ProjectStatus.values:
        projects = projects.filter(status=status)

    return render(
        request,
        "projects/project_list.html",
        {
            "projects": projects,
            "statuses": ProjectStatus.choices,
            "selected_status": status,
            "permissions": permission_map(permissions_for(request), request=request),
        },
    )


@organization_required
@permission_required("organization.manage_projects", legacy=ADMIN)
def project_create(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = ProjectForm(request.POST, organization=request.organization)
        if form.is_valid():
            with transaction.atomic():
                project = form.save(commit=False)
                project.organization = request.organization
                project.created_by = request.user
                project.save()
                add_project_member(
                    project=project,
                    user=request.user,
                    # The service takes a tenant-owned Role instance, never a key:
                    # only the instance is assignable (migration plan §5.1).
                    role=role_instance_for_key(
                        organization=request.organization, key="project_lead"
                    ),
                    actor=request.user,
                )
            messages.success(request, f"Project “{project.name}” created.")
            return redirect("projects:detail", pk=project.pk)
    else:
        form = ProjectForm(organization=request.organization)
    return render(
        request,
        "projects/project_form.html",
        {
            "form": form,
            "permissions": permission_map(permissions_for(request), request=request),
        },
    )


def _get_project(request: HttpRequest, pk) -> Project:
    """A project the caller is admitted to, or 404 (design §8.1, §14.1).

    Admission is decided by the policy queryset *before* the action permission,
    so a caller outside the project cannot distinguish it from a missing one.
    """
    project = get_object_or_404(visible_projects(request).select_related("team"), pk=pk)
    require(request, "project.view", project=project)
    return project


@organization_required
def project_detail(request: HttpRequest, pk) -> HttpResponse:
    project = _get_project(request, pk)
    tasks = project.tasks.select_related("assignee").order_by("-created_at")[:25]
    # The member roster is its own permission (design §10): a project contributor
    # does not see colleagues' addresses just because they may see the project.
    show_members = decision(
        request, "project.view_members", project=project, legacy=MEMBER
    )
    memberships = (
        project.memberships.select_related("user").order_by("user__email")
        if show_members
        else project.memberships.none()
    )
    return render(
        request,
        "projects/project_detail.html",
        {
            "project": project,
            "tasks": tasks,
            "memberships": memberships,
            "team_links": project.team_links.select_related("team").order_by(
                "team__name"
            ),
            "member_form": ProjectMemberForm(project=project) if show_members else None,
            "permissions": permission_map(
                permissions_for(request), project=project, request=request
            ),
        },
    )


@organization_required
def project_update(request: HttpRequest, pk) -> HttpResponse:
    project = _get_project(request, pk)
    require(request, "project.update", project=project, legacy=ADMIN)
    if request.method == "POST":
        form = ProjectForm(
            request.POST, instance=project, organization=request.organization
        )
        if form.is_valid():
            try:
                with transaction.atomic():
                    # The compatibility mirror is written by `save()`, and the
                    # project lock is the same one the task writes and the
                    # disconnect service take (migration plan §10.10).
                    Project.objects.select_for_update().get(pk=project.pk)
                    form.save()
            except ValidationError as exc:
                for field, errors in exc.message_dict.items():
                    for error in errors:
                        form.add_error(field if field in form.fields else None, error)
            else:
                messages.success(request, "Project updated.")
                return redirect("projects:detail", pk=project.pk)
    else:
        form = ProjectForm(instance=project, organization=request.organization)
    return render(
        request,
        "projects/project_form.html",
        {
            "form": form,
            "project": project,
            "permissions": permission_map(
                permissions_for(request), project=project, request=request
            ),
        },
    )


@organization_required
@require_POST
def project_add_member(request: HttpRequest, pk) -> HttpResponse:
    project = _get_project(request, pk)
    require(request, "project.manage_members", project=project, legacy=ADMIN)
    form = ProjectMemberForm(request.POST, project=project)
    if form.is_valid():
        try:
            add_project_member(
                project=project,
                user=form.cleaned_data["user"],
                role=form.cleaned_data["role"],
                actor=request.user,
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(request, "Project member added.")
    else:
        messages.error(request, "Choose a valid organization member and role.")
    return redirect("projects:detail", pk=project.pk)


@organization_required
@require_POST
def project_disconnect_team(request: HttpRequest, pk, team_id) -> HttpResponse:
    """Remove a team's participation from a project (migration plan §6.10).

    The project is resolved through the policy and the team inside the active
    organization; the link is resolved through this project. A team from another
    organization, or one this project is not connected to, is a 404 rather than a
    hint. The service refuses while a task of the project still references the
    team, and that refusal is reported, not swallowed.
    """
    project = _get_project(request, pk)
    require(request, "project.manage_teams", project=project, legacy=ADMIN)
    team = get_object_or_404(
        Team.objects.filter(organization=request.organization), pk=team_id
    )
    if not ProjectTeam.objects.filter(project=project, team=team).exists():
        raise Http404("No such team on this project.")
    try:
        disconnect_team_from_project(project=project, team=team)
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    else:
        messages.success(request, f"Team “{team.name}” disconnected from the project.")
    return redirect("projects:detail", pk=project.pk)

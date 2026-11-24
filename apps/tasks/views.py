from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.access.integration import (
    MEMBER,
    permission_map,
    require,
    visible_activities,
    visible_comments,
    visible_teams,
    visible_tasks,
)
from apps.access.mode import ENFORCE, access_control_mode
from apps.access.policies import users_admitted_to_project
from apps.accounts.models import User
from apps.activity.services import add_comment
from apps.organizations.permissions import organization_required, permissions_for
from apps.teams.models import Team

from .forms import TaskFilterForm, TaskForm
from .models import Task, TaskStatus
from .services import (
    assign_task,
    change_task_status,
    create_task,
    set_task_team,
    update_task,
)
from .transitions import allowed_targets


@organization_required
def task_list(request: HttpRequest) -> HttpResponse:
    # The policy (or, in `legacy`, the pre-Phase-6 tenant filter) is applied
    # before search, filters and pagination, so no excluded row is counted.
    tasks = visible_tasks(request).with_relations()

    filter_form = TaskFilterForm(request.GET or None, organization=request.organization)
    if filter_form.is_valid():
        data = filter_form.cleaned_data
        if data.get("q"):
            tasks = tasks.filter(
                Q(title__icontains=data["q"]) | Q(description__icontains=data["q"])
            )
        if data.get("status"):
            tasks = tasks.filter(status=data["status"])
        if data.get("priority"):
            tasks = tasks.filter(priority=data["priority"])
        if data.get("assignee") == "me":
            tasks = tasks.filter(assignee=request.user)
        elif data.get("assignee") == "none":
            tasks = tasks.filter(assignee__isnull=True)
        if data.get("project"):
            tasks = tasks.filter(project_id=data["project"])

    paginator = Paginator(tasks, 25)
    page = paginator.get_page(request.GET.get("page"))

    return render(
        request,
        "tasks/task_list.html",
        {
            "page_obj": page,
            "filter_form": filter_form,
            "tasks": page.object_list,
            "permissions": permission_map(permissions_for(request), request=request),
        },
    )


@organization_required
def task_create(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = TaskForm(request.POST, organization=request.organization)
        if form.is_valid():
            project = form.cleaned_data["project"]
            require(request, "task.create", project=project)
            _require_admitted_assignee(project, form.cleaned_data.get("assignee"))
            try:
                task = create_task(
                    organization=request.organization,
                    project=project,
                    team=form.cleaned_data["team"],
                    title=form.cleaned_data["title"],
                    description=form.cleaned_data["description"],
                    priority=form.cleaned_data["priority"],
                    assignee=form.cleaned_data["assignee"],
                    due_date=form.cleaned_data["due_date"],
                    actor=request.user,
                )
            except ValidationError as exc:
                for field, errors in exc.message_dict.items():
                    for error in errors:
                        form.add_error(field if field in form.fields else None, error)
            else:
                messages.success(request, f"Task “{task.title}” created.")
                return redirect("tasks:detail", pk=task.pk)
    else:
        form = TaskForm(organization=request.organization)

    return render(
        request,
        "tasks/task_form.html",
        {
            "form": form,
            "permissions": permission_map(permissions_for(request), request=request),
        },
    )


def _get_task(request: HttpRequest, pk) -> Task:
    """A task the caller may see, or 404 (design §8.3, §14.1).

    The policy queryset (or the legacy tenant filter) decides existence before
    any permission question is asked, so a non-admitted caller cannot tell an
    existing task from a missing one. ``task.view`` then decides whether the
    admitted caller may open it.
    """
    task = get_object_or_404(visible_tasks(request).with_relations(), pk=pk)
    require(request, "task.view", project=task.project, obj=task)
    return task


def _require_admitted_assignee(project, assignee) -> None:
    """Refuse an assignee who cannot see the project (enforcement mode only).

    In `legacy` the pre-Phase-6 rule (active organization membership plus the
    responsible team) is unchanged; the narrower admission rule is part of the
    policy this task converts to.
    """
    if assignee is None or access_control_mode() != ENFORCE:
        return
    if not users_admitted_to_project(project).filter(pk=assignee.pk).exists():
        raise PermissionDenied("That person is not assigned to this project.")


def _assignee_choices(task: Task, request: HttpRequest):
    """Active people who may actually receive this task.

    Once a task has a responsible team, its assignees are that team's active
    members — not every member of the organization (design §5.9). In enforcement
    mode they must also hold an admission path to the project, so assigning work
    never hands somebody a task they cannot open. A legacy task with no team
    keeps the organization-wide list so it stays editable; the service still
    refuses to assign it until a team is chosen.
    """
    organization = request.organization
    if access_control_mode() == ENFORCE:
        people = users_admitted_to_project(task.project).filter(
            memberships__organization=organization,
            memberships__is_active=True,
            memberships__membership_type="internal",
        )
    else:
        people = User.objects.filter(
            memberships__organization=organization,
            memberships__is_active=True,
        )
    if task.team_id:
        people = people.filter(
            team_memberships__team_id=task.team_id,
            team_memberships__is_active=True,
        )
    return people.distinct().order_by("email")


@organization_required
def task_detail(request: HttpRequest, pk) -> HttpResponse:
    task = _get_task(request, pk)
    comments = visible_comments(request, task=task).select_related("author")
    activities = visible_activities(request, task=task).select_related("actor")[:30]
    transition_options = [
        (value, TaskStatus(value).label) for value in allowed_targets(task.status)
    ]
    connected_teams = (
        visible_teams(request)
        .filter(project_links__project=task.project)
        .order_by("name")
    )
    return render(
        request,
        "tasks/task_detail.html",
        {
            "task": task,
            "comments": comments,
            "activities": activities,
            "transition_options": transition_options,
            "assignees": _assignee_choices(task, request),
            "connected_teams": connected_teams,
            "permissions": permission_map(
                permissions_for(request), project=task.project, request=request
            ),
        },
    )


@organization_required
def task_update(request: HttpRequest, pk) -> HttpResponse:
    task = _get_task(request, pk)
    require(request, "task.update", project=task.project, obj=task)
    if request.method == "POST":
        form = TaskForm(request.POST, instance=task, organization=request.organization)
        if form.is_valid():
            changes = dict(form.cleaned_data)
            submitted = changes.get("assignee")
            if submitted is not None and submitted.pk != task.assignee_id:
                _require_admitted_assignee(task.project, submitted)
            try:
                # One service decides side effects, exactly like the API edit.
                update_task(task=task, actor=request.user, changes=changes)
            except ValidationError as exc:
                for field, errors in exc.message_dict.items():
                    for error in errors:
                        form.add_error(field if field in form.fields else None, error)
            else:
                messages.success(request, "Task updated.")
                return redirect("tasks:detail", pk=task.pk)
    else:
        form = TaskForm(instance=task, organization=request.organization)
    return render(
        request,
        "tasks/task_form.html",
        {
            "form": form,
            "task": task,
            "permissions": permission_map(
                permissions_for(request), project=task.project, request=request
            ),
        },
    )


@organization_required
@require_POST
def task_change_status(request: HttpRequest, pk) -> HttpResponse:
    task = _get_task(request, pk)
    require(request, "task.change_status", project=task.project, obj=task)
    new_status = request.POST.get("status", "")
    if new_status not in TaskStatus.values:
        messages.error(request, "Unknown status.")
        return redirect("tasks:detail", pk=task.pk)
    try:
        change_task_status(task=task, new_status=new_status, actor=request.user)
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    else:
        messages.success(request, f"Task moved to {TaskStatus(new_status).label}.")
    return redirect("tasks:detail", pk=task.pk)


@organization_required
@require_POST
def task_assign(request: HttpRequest, pk) -> HttpResponse:
    task = _get_task(request, pk)
    require(request, "task.assign", project=task.project, obj=task)
    assignee_id = request.POST.get("assignee") or None
    assignee = None
    if assignee_id:
        # Inactive memberships, people outside the responsible team, people
        # without project admission and other organizations are all
        # indistinguishable from an unknown user (404).
        assignee = get_object_or_404(_assignee_choices(task, request), pk=assignee_id)
    try:
        assign_task(task=task, assignee=assignee, actor=request.user)
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    else:
        messages.success(request, "Assignment updated.")
    return redirect("tasks:detail", pk=task.pk)


@organization_required
@require_POST
def task_set_team(request: HttpRequest, pk) -> HttpResponse:
    """Change the task's single responsible team (migration plan §6.3).

    The choices are the project's connected teams only, so a manipulated POST
    cannot attach a team the project never declared — and a team from another
    organization is not even resolvable in this organization's scope.
    """
    task = _get_task(request, pk)
    require(request, "task.update", project=task.project, obj=task)
    team_id = request.POST.get("team") or None
    team = None
    if team_id:
        team = get_object_or_404(
            Team.objects.filter(
                organization=request.organization, project_links__project=task.project
            ),
            pk=team_id,
        )
    clear_assignee = request.POST.get("clear_assignee") == "on"
    try:
        set_task_team(
            task=task,
            team=team,
            actor=request.user,
            clear_assignee=clear_assignee,
        )
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    else:
        messages.success(request, "Responsible team updated.")
    return redirect("tasks:detail", pk=task.pk)


@organization_required
@require_POST
def task_comment(request: HttpRequest, pk) -> HttpResponse:
    task = _get_task(request, pk)
    require(request, "comment.create", project=task.project, obj=task, legacy=MEMBER)
    try:
        add_comment(
            author=request.user,
            organization=request.organization,
            body=request.POST.get("body", ""),
            task=task,
        )
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    return redirect("tasks:detail", pk=task.pk)

from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.activity.services import add_comment
from apps.organizations.permissions import organization_required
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
    tasks = Task.objects.for_organization(request.organization).with_relations()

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
        {"page_obj": page, "filter_form": filter_form, "tasks": page.object_list},
    )


@organization_required
def task_create(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = TaskForm(request.POST, organization=request.organization)
        if form.is_valid():
            try:
                task = create_task(
                    organization=request.organization,
                    project=form.cleaned_data["project"],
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

    return render(request, "tasks/task_form.html", {"form": form})


def _get_task(request: HttpRequest, pk) -> Task:
    return get_object_or_404(
        Task.objects.for_organization(request.organization).with_relations(), pk=pk
    )


def _assignee_choices(task: Task, organization):
    """Active people who may actually receive this task.

    Once a task has a responsible team, its assignees are that team's active
    members — not every member of the organization (design §5.9). A legacy task
    with no team keeps the organization-wide list so it stays editable; the
    service still refuses to assign it until a team is chosen.
    """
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
    comments = task.comments.select_related("author").order_by("created_at")
    activities = task.activities.select_related("actor").order_by("-created_at")[:30]
    transition_options = [
        (value, TaskStatus(value).label) for value in allowed_targets(task.status)
    ]
    connected_teams = Team.objects.filter(
        organization=request.organization, project_links__project=task.project
    ).order_by("name")
    return render(
        request,
        "tasks/task_detail.html",
        {
            "task": task,
            "comments": comments,
            "activities": activities,
            "transition_options": transition_options,
            "assignees": _assignee_choices(task, request.organization),
            "connected_teams": connected_teams,
        },
    )


@organization_required
def task_update(request: HttpRequest, pk) -> HttpResponse:
    task = _get_task(request, pk)
    if request.method == "POST":
        form = TaskForm(request.POST, instance=task, organization=request.organization)
        if form.is_valid():
            try:
                # One service decides side effects, exactly like the API edit.
                update_task(
                    task=task, actor=request.user, changes=dict(form.cleaned_data)
                )
            except ValidationError as exc:
                for field, errors in exc.message_dict.items():
                    for error in errors:
                        form.add_error(field if field in form.fields else None, error)
            else:
                messages.success(request, "Task updated.")
                return redirect("tasks:detail", pk=task.pk)
    else:
        form = TaskForm(instance=task, organization=request.organization)
    return render(request, "tasks/task_form.html", {"form": form, "task": task})


@organization_required
@require_POST
def task_change_status(request: HttpRequest, pk) -> HttpResponse:
    task = _get_task(request, pk)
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
    assignee_id = request.POST.get("assignee") or None
    assignee = None
    if assignee_id:
        # Inactive memberships, people outside the responsible team and other
        # organizations are all indistinguishable from an unknown user (404).
        assignee = get_object_or_404(
            _assignee_choices(task, request.organization), pk=assignee_id
        )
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

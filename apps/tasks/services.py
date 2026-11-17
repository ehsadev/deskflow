"""Task use-cases.

All state changes funnel through these functions so that transition rules,
timestamps, and the activity ledger cannot drift apart.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.activity.models import ActivityVerb
from apps.activity.services import record_activity
from apps.notifications import events as notification_events
from apps.organizations.models import Membership
from apps.projects.models import CLOSED_PROJECT_STATUSES

from .models import Task, TaskStatus
from .transitions import can_transition

# Fields whose change is material enough for the ledger. Status and assignee
# have their own events, so they are deliberately absent here.
TASK_UPDATED_FIELDS: tuple[str, ...] = (
    "title",
    "description",
    "project",
    "priority",
    "due_date",
)


@transaction.atomic
def create_task(
    *,
    organization,
    project,
    title: str,
    description: str = "",
    status: str = TaskStatus.BACKLOG,
    priority: str = "medium",
    assignee: User | None = None,
    due_date=None,
    actor: User,
) -> Task:
    if project.status in CLOSED_PROJECT_STATUSES:
        raise ValidationError(
            {
                "project": "New tasks cannot be created in a completed or archived project."
            }
        )

    task = Task(
        organization=organization,
        project=project,
        title=title.strip(),
        description=description,
        status=status,
        priority=priority,
        assignee=assignee,
        due_date=due_date,
        created_by=actor,
    )
    task.full_clean()
    task.save()
    record_activity(
        organization=organization,
        actor=actor,
        verb=ActivityVerb.CREATED,
        summary=f"{actor.display_name} created task “{task.title}”",
        task=task,
        project=project,
    )
    if assignee is not None:
        record_activity(
            organization=organization,
            actor=actor,
            verb=ActivityVerb.ASSIGNED,
            summary=f"{actor.display_name} assigned “{task.title}” to {assignee.display_name}",
            task=task,
            project=project,
            metadata={"assignee_id": str(assignee.pk)},
        )
        notification_events.task_assigned(task=task, actor=actor)
    return task


@transaction.atomic
def change_task_status(*, task: Task, new_status: str, actor: User) -> Task:
    """Move a task through its lifecycle, rejecting invalid transitions."""
    locked = Task.objects.select_for_update().get(pk=task.pk)
    previous = locked.status

    if not can_transition(previous, new_status):
        raise ValidationError(
            f"Cannot move a task from “{locked.get_status_display()}” to "
            f"“{TaskStatus(new_status).label}”."
        )
    if previous == new_status:
        return locked

    locked.status = new_status
    if new_status == TaskStatus.DONE:
        locked.completed_at = timezone.now()
    elif previous == TaskStatus.DONE:
        locked.completed_at = None

    locked.full_clean()
    locked.save(update_fields=["status", "completed_at", "updated_at"])

    record_activity(
        organization=locked.organization,
        actor=actor,
        verb=ActivityVerb.STATUS_CHANGED,
        summary=(
            f"{actor.display_name} moved “{locked.title}” from "
            f"{TaskStatus(previous).label} to {TaskStatus(new_status).label}"
        ),
        task=locked,
        project=locked.project,
        metadata={"from": previous, "to": new_status},
    )
    notification_events.task_status_changed(
        task=locked, actor=actor, previous_status=previous
    )
    return locked


@transaction.atomic
def assign_task(*, task: Task, assignee: User | None, actor: User) -> Task:
    locked = Task.objects.select_for_update().get(pk=task.pk)

    # The business rule lives here, not only in the callers: whoever invokes
    # this service gets the same answer as the HTML form and the API.
    if assignee is not None and not (
        Membership.objects.active()
        .filter(organization=locked.organization, user_id=assignee.pk)
        .exists()
    ):
        raise ValidationError(
            "The assignee must be an active member of the organization."
        )

    if locked.assignee_id == (assignee.pk if assignee is not None else None):
        # Re-submitting the same assignee is not a business event.
        return locked

    locked.assignee = assignee
    locked.full_clean()
    locked.save(update_fields=["assignee", "updated_at"])
    target = assignee.display_name if assignee else "nobody"
    record_activity(
        organization=locked.organization,
        actor=actor,
        verb=ActivityVerb.ASSIGNED,
        summary=f"{actor.display_name} assigned “{locked.title}” to {target}",
        task=locked,
        project=locked.project,
        metadata={"assignee_id": str(assignee.pk) if assignee else None},
    )
    if assignee is not None:
        notification_events.task_assigned(task=locked, actor=actor)
    return locked


@transaction.atomic
def update_task(*, task: Task, actor: User, changes: dict) -> Task:
    """Apply an edit through one path, whatever the caller (form or API).

    Material field changes produce a single ``UPDATED`` entry; assignment is
    delegated to :func:`assign_task`, so it keeps its own event and
    notification and cannot be duplicated by an edit that does not change it.
    """
    locked = Task.objects.select_for_update().get(pk=task.pk)
    changed: list[str] = []

    for field in TASK_UPDATED_FIELDS:
        if field not in changes:
            continue
        value = changes[field]
        if field == "title" and isinstance(value, str):
            value = value.strip()
        current = getattr(locked, field)
        if field == "project":
            current_id = getattr(locked, "project_id")
            if current_id == (value.pk if value is not None else None):
                continue
        elif current == value:
            continue
        setattr(locked, field, value)
        changed.append(field)

    if changed:
        locked.full_clean()
        locked.save(update_fields=[*changed, "updated_at"])
        record_activity(
            organization=locked.organization,
            actor=actor,
            verb=ActivityVerb.UPDATED,
            summary=f"{actor.display_name} updated task “{locked.title}”",
            task=locked,
            project=locked.project,
            metadata={"fields": changed},
        )

    if "assignee" in changes:
        assignee = changes["assignee"]
        locked = assign_task(task=locked, assignee=assignee, actor=actor)

    return locked

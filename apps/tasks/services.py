"""Task use-cases.

All state changes funnel through these functions so that transition rules,
timestamps, and the activity ledger cannot drift apart.

Phase 4 adds the responsible-team rules (design §5.9, migration plan §6):

* ``create_task`` requires a team and an assignee who is an active member of it;
* ``set_task_team`` is the only path that changes an existing task's team, and
  it refuses to silently drop an assignee who is not a member of the new team;
* ``assign_task`` refuses an assignee outside the task's responsible team, and
  refuses to assign a task that has no team at all (fail closed until the
  reconciliation report has been worked through).

Structural validation (same organization, connected to the project) lives in
``Task.clean()`` and is reached through ``full_clean()`` on every path, so the
services do not restate it.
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

TEAM_REQUIRED_MESSAGE = "A responsible team is required."
TEAM_MEMBER_REQUIRED_MESSAGE = (
    "The assignee must be an active member of the responsible team."
)

# Fields whose change is material enough for the ledger. Status, assignee and
# team have their own events, so they are deliberately absent here.
TASK_UPDATED_FIELDS: tuple[str, ...] = (
    "title",
    "description",
    "project",
    "priority",
    "due_date",
)


def _assignee_in_team(team_id, user_id) -> bool:
    """Whether ``user_id`` holds an active team assignment on ``team_id``."""
    from apps.teams.models import TeamMembership

    return (
        TeamMembership.objects.active()
        .filter(team_id=team_id, user_id=user_id)
        .exists()
    )


def _team_required_error() -> ValidationError:
    return ValidationError(
        {"team": ValidationError(TEAM_REQUIRED_MESSAGE, code="team_required")}
    )


@transaction.atomic
def create_task(
    *,
    organization,
    project,
    team,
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
    if team is None:
        # No derivation, no default: two connected teams have no single correct
        # answer, and a project without one has none either (plan §6.5).
        raise _team_required_error()

    task = Task(
        organization=organization,
        project=project,
        team=team,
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
        metadata={"team_id": str(task.team_id)},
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
def set_task_team(
    *, task: Task, team, actor: User, clear_assignee: bool = False
) -> Task:
    """Change a task's single responsible team, preserving every invariant.

    ``team`` must be connected to the task's project; that check lives in
    ``Task.clean()`` and runs under the row lock taken here. An assignee who is
    not an active member of the new team is never dropped silently: the call is
    refused unless the caller passes ``clear_assignee=True``, which is an
    explicit, audited decision. Passing ``None`` is refused — the service never
    unsets a responsible team, because that would create the legacy-open state
    this phase exists to eliminate.
    """
    # ``of=("self",)`` locks the task row only: ``team`` is nullable, and
    # PostgreSQL refuses FOR UPDATE on the nullable side of an outer join.
    locked = (
        Task.objects.select_for_update(of=("self",))
        .select_related("project", "team")
        .get(pk=task.pk)
    )
    if team is None:
        raise _team_required_error()

    previous_team_id = locked.team_id
    previous_assignee_id = locked.assignee_id
    assignee_cleared = False

    if locked.assignee_id and not _assignee_in_team(team.pk, locked.assignee_id):
        if not clear_assignee:
            raise ValidationError(
                {
                    "assignee": ValidationError(
                        "The assignee is not an active member of the new responsible "
                        "team; reassign the task or clear the assignee explicitly.",
                        code="assignee_not_in_team",
                    )
                }
            )
        locked.assignee = None
        assignee_cleared = True

    if previous_team_id == team.pk and not assignee_cleared:
        # Re-submitting the same team is not a business event.
        return locked

    locked.team = team
    locked.full_clean()
    update_fields = ["team", "updated_at"]
    if assignee_cleared:
        update_fields.append("assignee")
    locked.save(update_fields=update_fields)

    record_activity(
        organization=locked.organization,
        actor=actor,
        verb=ActivityVerb.TEAM_ASSIGNED,
        summary=f"{actor.display_name} made {team.name} responsible for “{locked.title}”",
        task=locked,
        project=locked.project,
        metadata={
            "from_team_id": str(previous_team_id) if previous_team_id else None,
            "to_team_id": str(team.pk),
            "assignee_cleared": assignee_cleared,
            "previous_assignee_id": (
                str(previous_assignee_id) if previous_assignee_id else None
            ),
        },
    )
    return locked


@transaction.atomic
def assign_task(*, task: Task, assignee: User | None, actor: User) -> Task:
    locked = (
        Task.objects.select_for_update(of=("self",))
        .select_related("team")
        .get(pk=task.pk)
    )

    target_id = assignee.pk if assignee is not None else None
    if target_id is None and locked.assignee_id is None:
        # Clearing nobody is not a business event. Checked before the team rule
        # so a legacy task with no team and no assignee stays editable.
        return locked

    # The business rule lives here, not only in the callers: whoever invokes
    # this service gets the same answer as the HTML form and the API.
    if assignee is not None:
        if not locked.team_id:
            raise ValidationError(
                {
                    "assignee": ValidationError(
                        "Assign a responsible team before assigning the task.",
                        code="team_required",
                    )
                }
            )
        if (
            not Membership.objects.active()
            .filter(organization=locked.organization, user_id=assignee.pk)
            .exists()
        ):
            raise ValidationError(
                "The assignee must be an active member of the organization."
            )
        if not _assignee_in_team(locked.team_id, assignee.pk):
            raise ValidationError(
                {
                    "assignee": ValidationError(
                        TEAM_MEMBER_REQUIRED_MESSAGE, code="assignee_not_in_team"
                    )
                }
            )

    if locked.assignee_id == target_id:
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

    Material field changes produce a single ``UPDATED`` entry; assignment and
    the responsible team are delegated to :func:`assign_task` and
    :func:`set_task_team`, so each keeps its own event and notification.

    ``team=None`` means "not provided" rather than "clear": the responsible team
    is never unset (the legacy-open state is what Phase 4 reconciles away).
    """
    locked = (
        Task.objects.select_for_update(of=("self",))
        .select_related("project", "team")
        .get(pk=task.pk)
    )
    changed: list[str] = []

    for field in TASK_UPDATED_FIELDS:
        if field not in changes:
            continue
        value = changes[field]
        if field == "title" and isinstance(value, str):
            value = value.strip()
        current = getattr(locked, field)
        if field == "project":
            current_id = locked.project_id
            if current_id == (value.pk if value is not None else None):
                continue
        elif current == value:
            continue
        setattr(locked, field, value)
        changed.append(field)

    previous_team_id = locked.team_id
    previous_assignee_id = locked.assignee_id
    new_team = changes.get("team")
    team_changed = new_team is not None and new_team.pk != previous_team_id
    if team_changed:
        locked.team = new_team

    if team_changed and "assignee" in changes:
        # A reassignment submitted in the same edit authorises the temporary
        # clear; the new assignee is validated by `assign_task` below and the
        # old one is only dropped because the caller replaced them.
        pending = changes["assignee"]
        if pending is None or pending.pk != previous_assignee_id:
            locked.assignee = None

    if changed or team_changed:
        # Validates the final state as a pair: a project move that strands the
        # team, or a team change that strands the assignee, is refused here and
        # no part of the edit is written.
        locked.full_clean()
        update_fields = [*changed, *(["team"] if team_changed else []), "updated_at"]
        locked.save(update_fields=update_fields)
        if changed:
            record_activity(
                organization=locked.organization,
                actor=actor,
                verb=ActivityVerb.UPDATED,
                summary=f"{actor.display_name} updated task “{locked.title}”",
                task=locked,
                project=locked.project,
                metadata={"fields": changed},
            )
        if team_changed:
            record_activity(
                organization=locked.organization,
                actor=actor,
                verb=ActivityVerb.TEAM_ASSIGNED,
                summary=(
                    f"{actor.display_name} made {locked.team.name} responsible "
                    f"for “{locked.title}”"
                ),
                task=locked,
                project=locked.project,
                metadata={
                    "from_team_id": (
                        str(previous_team_id) if previous_team_id else None
                    ),
                    "to_team_id": str(locked.team_id),
                    "assignee_cleared": (
                        previous_assignee_id is not None and locked.assignee_id is None
                    ),
                    "previous_assignee_id": (
                        str(previous_assignee_id) if previous_assignee_id else None
                    ),
                },
            )

    if "assignee" in changes:
        locked = assign_task(task=locked, assignee=changes["assignee"], actor=actor)

    return locked

"""Task use-cases.

All state changes funnel through these functions so that transition rules,
timestamps, and the activity ledger cannot drift apart.

Phase 4 adds the responsible-team rules (design §5.9, migration plan §6):

* ``create_task`` requires a team and validates the assignee against it;
* ``set_task_team`` is the only path that changes an existing task's team, and
  it refuses to silently drop an assignee who is not a member of the new team;
* ``assign_task`` refuses an assignee outside the task's responsible team, and
  refuses to assign a task that has no team at all (fail closed until the
  reconciliation report has been worked through).

Assignee *eligibility* is enforced by the operations that introduce or
re-validate an assignment, never by ``Task.clean()``. It is a time-dependent
rule, not a property of the row: a person can leave a team or an organization
while the tasks they hold are still open, and those tasks must keep moving
through their lifecycle (design §5.11, plan §6.10). The rule has two conditions
— an active ``Membership`` in the task's organization and an active
``TeamMembership`` on the responsible team — and both are checked, including for
an assignee retained across a team change. Structural rules (same organization,
connected to the project) stay in ``Task.clean()`` and are reached through
``full_clean()`` on every path.

Locking (plan §6.10). A write that checks or changes the project/team pair takes
the project row lock before the check, so the pair it validates is the pair it
writes. ``create_task`` locks the project it saves. An existing-task write locks
the task row first (the row it updates) and then that task's project; no path in
the repository locks a project and then an existing task row, so the two orders
cannot form a cycle. ``disconnect_team_from_project()`` holds the same project
lock, so a connection cannot be removed between the check and the task write. Every
eligibility decision — a new assignment and an assignee retained across a team
change — locks ``Membership`` and then ``TeamMembership``, the order
``remove_member()`` takes, so a revocation cannot commit between the check and
the write it authorizes.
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
from apps.projects.models import CLOSED_PROJECT_STATUSES, Project

from .models import Task, TaskStatus
from .transitions import can_transition

TEAM_REQUIRED_MESSAGE = "A responsible team is required."
TEAM_MEMBER_REQUIRED_MESSAGE = (
    "The assignee must be an active member of the responsible team."
)
ASSIGNEE_ORGANIZATION_REQUIRED_MESSAGE = (
    "The assignee must be an active organization member."
)
INELIGIBLE_NEW_TEAM_MESSAGE = (
    "The assignee is not an active member of the new responsible team; reassign "
    "the task or clear the assignee explicitly."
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


def _eligibility_error(
    *, organization_id, team_id, assignee_id, team_change: bool = False
) -> ValidationError | None:
    """Lock the rows the decision reads and describe the first failed condition.

    The contract has two conditions: an active ``Membership`` in the task's
    organization and an active ``TeamMembership`` on the responsible team. Both
    are checked for a new assignment and for an assignee retained across a team
    change, because the second operation re-decides who may hold the task
    (plan §6.10).

    The rows are locked in the order ``remove_member()`` takes them — the
    ``Membership`` first, then the ``TeamMembership`` — so a revocation cannot
    commit between this decision and the write it authorizes. The team condition
    is reported first: a revoked membership removes both rows, and
    ``assignee_not_in_team`` is the reason the reconciliation report already
    uses for that state.
    """
    from apps.teams.models import TeamMembership

    membership = (
        Membership.objects.select_for_update(of=("self",))
        .filter(
            organization_id=organization_id,
            user_id=assignee_id,
            is_active=True,
            organization__is_active=True,
        )
        .first()
    )
    assignment = (
        TeamMembership.objects.select_for_update(of=("self",))
        .filter(team_id=team_id, user_id=assignee_id, is_active=True)
        .first()
    )
    if assignment is None:
        message = (
            INELIGIBLE_NEW_TEAM_MESSAGE if team_change else TEAM_MEMBER_REQUIRED_MESSAGE
        )
        return ValidationError(
            {"assignee": ValidationError(message, code="assignee_not_in_team")}
        )
    if membership is None:
        return ValidationError({"assignee": ASSIGNEE_ORGANIZATION_REQUIRED_MESSAGE})
    return None


def _team_required_error() -> ValidationError:
    return ValidationError(
        {"team": ValidationError(TEAM_REQUIRED_MESSAGE, code="team_required")}
    )


def _lock_project(project: Project) -> Project:
    """Lock the project row a team-connection check is validated against.

    The same lock is taken by ``disconnect_team_from_project()`` and by every
    task write, which is what makes "the team is still connected" true at the
    moment the task is written (plan §6.10).
    """
    return Project.objects.select_for_update().get(pk=project.pk)


def _lock_task(task: Task, *, relations: tuple[str, ...] = ("project", "team")) -> Task:
    """Lock the task row, with the relations the checks read.

    ``of=("self",)`` keeps the lock on the task: ``team`` is nullable, and
    PostgreSQL refuses ``FOR UPDATE`` on the nullable side of an outer join.
    """
    return (
        Task.objects.select_for_update(of=("self",))
        .select_related(*relations)
        .get(pk=task.pk)
    )


def _require_eligible_assignee(
    *, organization_id, team_id, assignee_id, team_change: bool = False
) -> None:
    """Refuse an assignee who may not hold this task right now.

    Called for a *new* assignment and for an assignee retained across a team
    change: the retained case re-decides eligibility in the same way, so it must
    not check the team alone. Keeping an assignee who has since left, without a
    team change, is the state this phase accepts and reports, never rewrites
    (design §5.11). The two rows the decision reads are locked in the order
    ``remove_member()`` takes them, so a revocation either lands first — and
    this call refuses — or lands after the write commits, leaving a historical
    assignment for the report to list and Phase 6 to deny at read time.
    """
    error = _eligibility_error(
        organization_id=organization_id,
        team_id=team_id,
        assignee_id=assignee_id,
        team_change=team_change,
    )
    if error is not None:
        raise error


def _assignee_transition_metadata(*, previous_assignee_id, assignee_id) -> dict:
    """How the responsible-team event describes the assignee.

    Derived from the operation's *final* state, so a combined team and assignee
    edit cannot report a clear that the assignment then undoes. ``cleared`` and
    ``replaced`` are the two ways an assignee changes; ``retained`` says the
    person did not (plan §6.10).
    """
    return {
        "assignee_cleared": previous_assignee_id is not None and assignee_id is None,
        "assignee_replaced": (
            previous_assignee_id is not None
            and assignee_id is not None
            and assignee_id != previous_assignee_id
        ),
        "assignee_retained": (
            previous_assignee_id is not None and assignee_id == previous_assignee_id
        ),
        "previous_assignee_id": (
            str(previous_assignee_id) if previous_assignee_id else None
        ),
        "assignee_id": str(assignee_id) if assignee_id else None,
    }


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
    # The project is locked before its status and its team connection are read:
    # the row that is validated is the row the task is written against, and a
    # concurrent disconnect cannot slip between the check and the insert.
    locked_project = _lock_project(project)
    if locked_project.status in CLOSED_PROJECT_STATUSES:
        raise ValidationError(
            {
                "project": "New tasks cannot be created in a completed or archived project."
            }
        )
    if team is None:
        # No derivation, no default: two connected teams have no single correct
        # answer, and a project without one has none either (plan §6.5).
        raise _team_required_error()
    if assignee is not None:
        _require_eligible_assignee(
            organization_id=organization.pk,
            team_id=team.pk,
            assignee_id=assignee.pk,
        )

    task = Task(
        organization=organization,
        project=locked_project,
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
        project=locked_project,
        metadata={"team_id": str(task.team_id)},
    )
    if assignee is not None:
        record_activity(
            organization=organization,
            actor=actor,
            verb=ActivityVerb.ASSIGNED,
            summary=f"{actor.display_name} assigned “{task.title}” to {assignee.display_name}",
            task=task,
            project=locked_project,
            metadata={"assignee_id": str(assignee.pk)},
        )
        notification_events.task_assigned(task=task, actor=actor)
    return task


@transaction.atomic
def change_task_status(*, task: Task, new_status: str, actor: User) -> Task:
    """Move a task through its lifecycle, rejecting invalid transitions.

    The structural rules are re-checked, but not the assignee's eligibility: a
    person who has left the team does not freeze the task they hold
    (plan §6.10).
    """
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
    ``Task.clean()`` and runs under the task and project locks taken here. An
    assignee who is denied by either eligibility condition — an active
    organization membership or an active assignment on the new team — is never
    dropped silently: the call is refused unless the caller passes
    ``clear_assignee=True``, which is an explicit, audited decision. Passing
    ``None`` is refused — the service never unsets a responsible team, because
    that would create the legacy-open state this phase exists to eliminate.
    """
    if team is None:
        raise _team_required_error()

    locked = _lock_task(task)
    # Taking the project lock is what serializes this check with
    # `disconnect_team_from_project()`: either the disconnect commits first and
    # the connection check below fails, or this write holds the project until
    # the new team is committed.
    _lock_project(locked.project)

    previous_team_id = locked.team_id
    previous_assignee_id = locked.assignee_id
    assignee_cleared = False

    if locked.assignee_id:
        # Re-validating a retained assignee is eligibility-sensitive, so both
        # conditions are checked under the membership locks; an explicit clear
        # is the one way past a refusal (plan §6.10).
        eligibility_error = _eligibility_error(
            organization_id=locked.organization_id,
            team_id=team.pk,
            assignee_id=locked.assignee_id,
            team_change=True,
        )
        if eligibility_error is not None:
            if not clear_assignee:
                raise eligibility_error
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
            **_assignee_transition_metadata(
                previous_assignee_id=previous_assignee_id,
                assignee_id=locked.assignee_id,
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
    if locked.assignee_id == target_id:
        # Re-submitting the current assignee is not a new assignment: it grants
        # no eligibility, and a historical assignee who has since left must not
        # block an unrelated edit or a clear (plan §6.10).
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
        _require_eligible_assignee(
            organization_id=locked.organization_id,
            team_id=locked.team_id,
            assignee_id=assignee.pk,
        )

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
    the responsible team are delegated to :func:`assign_task` and the team rules
    below, so each keeps its own event and notification.

    ``team=None`` means "not provided" rather than "clear": the responsible team
    is never unset (the legacy-open state is what Phase 4 reconciles away).

    Assignee eligibility is re-checked only when the edit introduces an assignee
    or changes the responsible team, and then both conditions are checked. An
    existing assignee who has since left is retained by an unrelated edit, and is
    refused when the team moves under them (plan §6.10).
    """
    locked = _lock_task(task)

    target_project = locked.project
    pair_in_changes = "project" in changes or "team" in changes
    if pair_in_changes:
        # The pair is validated against the project that is actually saved, and
        # that project is locked first (plan §6.10).
        target_project = _lock_project(changes.get("project") or locked.project)

    changed: list[str] = []

    for field in TASK_UPDATED_FIELDS:
        if field not in changes:
            continue
        value = changes[field]
        if field == "title" and isinstance(value, str):
            value = value.strip()
        if field == "project":
            if value is None:
                # The service never unsets a project: a caller that passes
                # ``None`` explicitly is refused, exactly as ``full_clean()``
                # refused the null column before.
                raise ValidationError({"project": "A project is required."})
            if locked.project_id == target_project.pk:
                continue
            locked.project = target_project
            changed.append(field)
            continue
        current = getattr(locked, field)
        if current == value:
            continue
        setattr(locked, field, value)
        changed.append(field)

    previous_team_id = locked.team_id
    previous_assignee_id = locked.assignee_id
    new_team = changes.get("team")
    team_changed = new_team is not None and new_team.pk != previous_team_id
    if team_changed:
        locked.team = new_team

    assignee_in_changes = "assignee" in changes
    if team_changed and assignee_in_changes:
        # A reassignment submitted in the same edit authorises the temporary
        # clear; the new assignee is validated by `assign_task` below and the
        # old one is only dropped because the caller replaced them.
        pending = changes["assignee"]
        if pending is None or pending.pk != previous_assignee_id:
            locked.assignee = None

    if team_changed and locked.assignee_id is not None:
        # Replacing or clearing the assignee in the same edit is the explicit
        # decision this rule asks for; retaining them is refused unless both the
        # organization and the new team still admit them (plan §6.3).
        _require_eligible_assignee(
            organization_id=locked.organization_id,
            team_id=locked.team_id,
            assignee_id=locked.assignee_id,
            team_change=True,
        )

    if changed or team_changed:
        # Validates the final state as a pair: a project move that strands the
        # team is refused here and no part of the edit is written.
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
            # The metadata describes the *final* assignee of this edit, which
            # the assignment below may still change; the row is written in the
            # same transaction, so a refusal leaves neither behind.
            final_assignee_id = locked.assignee_id
            if assignee_in_changes:
                pending = changes["assignee"]
                final_assignee_id = pending.pk if pending is not None else None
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
                    **_assignee_transition_metadata(
                        previous_assignee_id=previous_assignee_id,
                        assignee_id=final_assignee_id,
                    ),
                },
            )

    if assignee_in_changes:
        locked = assign_task(task=locked, assignee=changes["assignee"], actor=actor)

    return locked

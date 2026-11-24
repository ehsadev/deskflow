"""Team assignment use-cases (Phase 3).

A team assignment is internal-only: the person must hold an active **internal**
organization membership, and the role must be an active, team-scoped role owned
by the team's organization. A global template, another tenant's role, a
wrong-scope role and a deactivated role are refused before anything is written.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.access.legacy import legacy_role_value
from apps.access.services import resolve_assignable_role

from .models import Team, TeamMembership


def _legacy_value(role) -> str | None:
    """The documented compatibility value, never the role key (plan §5.4)."""
    return legacy_role_value(role, scope_type="team")


def _require_internal_membership(*, team: Team, user):
    from apps.organizations.models import Membership

    membership = (
        Membership.objects.select_for_update()
        .filter(
            organization_id=team.organization_id,
            user=user,
            is_active=True,
        )
        .first()
    )
    if membership is None:
        raise ValidationError(
            "Team members must be active members of the organization.",
            code="membership_inactive",
        )
    if membership.membership_type != "internal":
        # Requirement 2.2: a client must not climb into project or task access
        # through a team. Rejecting the row makes the rule visible; the Phase 6
        # resolver ignores team grants for external members as well.
        raise ValidationError(
            "An external member cannot hold a team assignment.",
            code="membership_external",
        )
    return membership


@transaction.atomic
def add_team_member(*, team: Team, user, role, actor) -> TeamMembership:
    """Grant (or re-activate) one team assignment after validating it."""
    _require_internal_membership(team=team, user=user)
    resolved = resolve_assignable_role(
        role, organization=team.organization, scope_type="team"
    )
    assignment = (
        TeamMembership.objects.select_for_update().filter(team=team, user=user).first()
    )
    if assignment is None:
        return TeamMembership.objects.create(
            team=team,
            user=user,
            role=resolved,
            legacy_role=_legacy_value(resolved),
            is_active=True,
        )
    assignment.role = resolved
    assignment.legacy_role = _legacy_value(resolved)
    assignment.is_active = True
    assignment.save(update_fields=["role", "legacy_role", "is_active", "updated_at"])
    return assignment


@transaction.atomic
def set_team_member_role(*, membership: TeamMembership, role, actor) -> TeamMembership:
    """Change one team assignment's role, with the same validation as creation."""
    locked = (
        TeamMembership.objects.select_for_update()
        .select_related("team", "user")
        .get(pk=membership.pk)
    )
    _require_internal_membership(team=locked.team, user=locked.user)
    resolved = resolve_assignable_role(
        role, organization=locked.team.organization, scope_type="team"
    )
    locked.role = resolved
    locked.legacy_role = _legacy_value(resolved)
    locked.save(update_fields=["role", "legacy_role", "updated_at"])
    return locked


@transaction.atomic
def remove_team_member(*, membership: TeamMembership, actor) -> TeamMembership:
    """Revoke one team assignment instead of deleting its history.

    Design §5.3/§11.3: a team assignment is a record, so removal is a flag. The
    row is re-read under a lock so a concurrent write cannot slip an assignment
    in after the check.

    Open work on the team blocks removal (design §8.4): deactivating the row
    would leave a task assigned to someone with no team role and no authorized
    path to reassign it. The caller reports the refusal; nothing is deleted.
    """
    from apps.tasks.models import OPEN_TASK_STATUSES, Task

    locked = (
        TeamMembership.objects.select_for_update()
        .select_related("team", "user")
        .get(pk=membership.pk)
    )
    has_open_work = Task.objects.filter(
        team_id=locked.team_id,
        assignee_id=locked.user_id,
        status__in=OPEN_TASK_STATUSES,
    ).exists()
    if has_open_work:
        raise ValidationError(
            "Reassign this person's open tasks on the team before removing them.",
            code="open_tasks",
        )
    if not locked.is_active:
        return locked
    locked.is_active = False
    locked.save(update_fields=["is_active", "updated_at"])
    return locked

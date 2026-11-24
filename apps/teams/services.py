"""Team use-cases (Phase 3, extended in Phase 6).

A team assignment is internal-only: the person must hold an active **internal**
organization membership, and the role must be an active, team-scoped role owned
by the team's organization. A global template, another tenant's role, a
wrong-scope role and a deactivated role are refused before anything is written.

Team creation lives here as well: the creator is granted the tenant's seeded
``team_manager`` instance in the same transaction that writes the team, because
``team.manage_members`` is team-scoped and a team with no member would have no
one able to add the first one.
"""

from __future__ import annotations

from typing import Final

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.access.legacy import legacy_role_value
from apps.access.services import resolve_assignable_role, role_instance_for_key

from .models import Team, TeamMembership

#: The seeded team role a team's creator holds from the moment the team exists.
TEAM_MANAGER_KEY: Final = "team_manager"


def _legacy_value(role) -> str | None:
    """The documented compatibility value, never the role key (plan §5.4)."""
    return legacy_role_value(role, scope_type="team")


def _require_internal_membership(*, organization_id, user):
    """The actor's active internal membership in the tenant, under a lock.

    Shared by every team write, including team creation: the creator must be an
    active member before a team role can be granted, and an external membership
    is refused rather than silently skipped.
    """
    from apps.organizations.models import Membership

    membership = (
        Membership.objects.select_for_update()
        .filter(
            organization_id=organization_id,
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
def create_team(*, organization, name: str, description: str = "", actor) -> Team:
    """Create a team and grant its creator the tenant's manager role.

    ``team.manage_members`` is team-scoped (design §7.3), so a team whose
    creator holds no team row has nobody who can add the first member — the
    bootstrap gap that left a freshly created team unmanageable. The creator is
    therefore granted the organization's own ``team_manager`` instance in the
    same transaction that writes the team: an explicit, intentional membership
    during resource creation, not a repair of a permission denial and not a
    grant to anybody else.

    The role is resolved through the canonical write-time predicate, so a
    missing, deactivated, wrong-scope, foreign or template role raises instead
    of falling back to a weaker one, and no team row is written. No id or key
    comes from the caller.

    Organization-level authority to create a team remains the caller's gate
    (``organization.manage_teams``); this service re-checks the one condition
    the grant needs, an active **internal** membership, so an external member
    can never acquire a team assignment through creation.
    """
    _require_internal_membership(organization_id=organization.pk, user=actor)
    manager_role = resolve_assignable_role(
        role_instance_for_key(organization=organization, key=TEAM_MANAGER_KEY),
        organization=organization,
        scope_type="team",
    )
    team = Team.objects.create(
        organization=organization,
        name=name,
        description=description,
        created_by=actor,
    )
    TeamMembership.objects.create(
        team=team,
        user=actor,
        role=manager_role,
        legacy_role=_legacy_value(manager_role),
        is_active=True,
    )
    return team


@transaction.atomic
def add_team_member(*, team: Team, user, role, actor) -> TeamMembership:
    """Grant (or re-activate) one team assignment after validating it."""
    _require_internal_membership(organization_id=team.organization_id, user=user)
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
    _require_internal_membership(
        organization_id=locked.team.organization_id, user=locked.user
    )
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

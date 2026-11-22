"""Project assignment use-cases (Phase 3).

Every project assignment is written here, so the three checks that cannot be a
database constraint are applied once: the person must hold an active organization
membership, the role must be assignable in the project's tenant, and an external
member may only receive a client-safe role (``EXTERNAL_PERMISSION_ALLOWLIST``).
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.access.legacy import legacy_role_value
from apps.access.services import (
    external_permission_allowlist,
    permission_codes_for_role,
    resolve_assignable_role,
)

from .models import Project, ProjectMembership, ProjectTeam


def _legacy_value(role) -> str | None:
    """The documented compatibility value, never the role key (plan §5.4)."""
    return legacy_role_value(role, scope_type="project")


@transaction.atomic
def add_project_member(*, project: Project, user, role, actor) -> ProjectMembership:
    """Grant (or re-activate) one project assignment.

    ``role`` is a ``Role`` or a role id. The role is resolved against the
    project's organization *inside* this transaction, so the row lock lasts until
    the assignment commits. A service-level refusal writes nothing.
    """
    from apps.organizations.models import Membership, MembershipType

    organization = project.organization
    membership = (
        Membership.objects.select_for_update()
        .filter(organization=organization, user=user, is_active=True)
        .first()
    )
    if membership is None:
        raise ValidationError(
            "Project members must be active members of the organization.",
            code="membership_inactive",
        )

    resolved = resolve_assignable_role(
        role, organization=organization, scope_type="project"
    )

    if membership.membership_type == MembershipType.EXTERNAL:
        if not permission_codes_for_role(resolved) <= external_permission_allowlist():
            raise ValidationError(
                "That role is not available to an external member.",
                code="role_not_allowed_for_external",
            )

    assignment = (
        ProjectMembership.objects.select_for_update()
        .filter(project=project, user=user)
        .first()
    )
    if assignment is None:
        return ProjectMembership.objects.create(
            project=project,
            user=user,
            role=resolved,
            legacy_role=_legacy_value(resolved),
            is_active=True,
        )
    # A revoked row is re-activated deliberately by this explicit grant, never
    # automatically by a membership or invitation change.
    assignment.role = resolved
    assignment.legacy_role = _legacy_value(resolved)
    assignment.is_active = True
    assignment.save(update_fields=["role", "legacy_role", "is_active", "updated_at"])
    return assignment


@transaction.atomic
def connect_team_to_project(*, project: Project, team) -> tuple[ProjectTeam, bool]:
    """Associate a team with a project through the durable join.

    The tenant pair is validated here because ``get_or_create`` does not call
    ``ProjectTeam.clean()``. A duplicate association is not an error: the
    existing row is returned and ``created`` is ``False``, which makes the
    operation safe to retry. Authorization belongs to the caller (the project
    form is organization-admin only); this service grants no access.
    """
    locked = Project.objects.select_for_update().get(pk=project.pk)
    if team.organization_id != locked.organization_id:
        raise ValidationError(
            {
                "team": ValidationError(
                    "The team belongs to another organization.",
                    code="team_wrong_organization",
                )
            }
        )
    return ProjectTeam.objects.get_or_create(project=locked, team=team)


@transaction.atomic
def disconnect_team_from_project(*, project: Project, team) -> bool:
    """Remove a team's participation, refusing to strand its tasks.

    A task's responsible team must stay connected to its project (design
    §5.11), so a link that tasks of this project still reference is not
    removable. When the removed team is also the legacy ``Project.team`` value,
    the compatibility column is cleared in the same transaction: leaving it
    would re-create the link on the project's next save.

    The project row lock is the serialization contract with the task writes
    (migration plan §6.10): a concurrent ``create_task``/``set_task_team`` holds
    the same lock while it validates the connection and writes the task, so this
    check either sees that task and refuses, or runs first and the task write
    finds no link.
    """
    locked = Project.objects.select_for_update().get(pk=project.pk)
    if locked.tasks.filter(team=team).exists():
        raise ValidationError(
            {
                "team": ValidationError(
                    "Tasks still reference this team; reassign them first.",
                    code="team_has_tasks",
                )
            }
        )
    link = ProjectTeam.objects.filter(project=locked, team=team).first()
    if link is None:
        return False
    link.delete()
    if locked.team_id == team.pk:
        locked.team = None
        locked.save(update_fields=["team", "updated_at"])
    return True


@transaction.atomic
def revoke_project_member(*, project: Project, user) -> bool:
    """Deactivate one assignment without deleting its history.

    Returns whether an active row was switched off. Called by an explicit
    operator action or by membership revocation; never by a read path.
    """
    return bool(
        ProjectMembership.objects.filter(
            project=project, user=user, is_active=True
        ).update(is_active=False)
    )

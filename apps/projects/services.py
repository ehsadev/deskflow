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

from .models import Project, ProjectMembership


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

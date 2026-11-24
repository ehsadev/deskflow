"""Organization use-cases that must stay transactionally consistent."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.access.legacy import legacy_role_value
from apps.access.services import (
    provision_organization_roles,
    require_grantable,
    require_permission,
    role_instance_for_key,
)
from apps.accounts.models import User

from .models import (
    Invitation,
    Membership,
    MembershipTransition,
    MembershipType,
    Organization,
)
from .roles import Role
from .rollout import require_external_rollout
from .session import add_authorization_version


@transaction.atomic
def create_organization(
    *, name: str, description: str, owner: User, session=None
) -> Organization:
    """Create an organization, its first owner membership, and its roles.

    An organization with no owner would be unmanageable, and one without its
    Role instances could grant no role at all, so the organization, the owner
    membership and the provisioned instances are written in one transaction.

    The owner membership is written with ``membership_type="internal"`` as a
    literal: no caller argument can make it anything else (migration plan §9.7
    writer 2).
    """
    # Re-read and lock the account: a caller can hold a stale instance whose
    # email or verification state no longer matches the database. Only the
    # locked row is authoritative for the owner membership.
    account = get_user_model().objects.select_for_update().get(pk=owner.pk)
    if not account.is_email_verified:
        raise ValidationError(
            "Verify your email address before creating an organization."
        )
    organization = Organization(name=name, description=description, created_by=account)
    organization.full_clean(exclude=["slug"])
    organization.save()
    # Provisioning precedes the membership: the owner role is one of the
    # instances it creates, and every membership must reference an
    # organization-owned role rather than a template.
    provision_organization_roles(organization=organization)
    owner_role = role_instance_for_key(organization=organization, key=Role.OWNER)
    if owner_role is None:
        raise ValidationError(
            "The organization has no owner role.", code="role_missing"
        )
    membership = Membership.objects.create(
        organization=organization,
        user=account,
        organization_role=owner_role,
        legacy_role=legacy_role_value(owner_role, scope_type="organization"),
        membership_type=MembershipType.INTERNAL,
        is_active=True,
    )
    if session is not None:
        add_authorization_version(session, membership)
    return organization


@transaction.atomic
def add_or_invite_member(
    *,
    organization: Organization,
    email: str,
    role: str,
    invited_by: User,
    session=None,
) -> tuple[str, Membership | Invitation | None]:
    """Add an existing user directly, or create a pending invitation.

    Returns `("membership", obj)` or `("invitation", obj)` so the caller can
    report exactly what happened instead of guessing.

    The inviter is the grant authority: they must hold
    ``organization.manage_members``, the role must be assignable in this tenant,
    and every permission in it must already be one the inviter holds (design
    §7.4, §9.7). A refusal writes nothing.
    """
    email = email.strip().lower()
    if role == Role.OWNER:
        raise ValidationError(
            "Transfer of ownership requires an explicit transfer action."
        )

    # Serialize invitation decisions for this organization. The row lock makes
    # the "expire stale rows, then check for a live one" sequence atomic, so two
    # concurrent invites cannot both observe an empty set and insert.
    locked_organization = Organization.objects.select_for_update().get(
        pk=organization.pk
    )
    require_permission(
        invited_by, "organization.manage_members", organization=locked_organization
    )
    granted_role = require_grantable(
        invited_by,
        role_instance_for_key(organization=locked_organization, key=role),
        organization=locked_organization,
    )
    # The compatibility value written by both paths below (migration plan §5.4).
    # It is the documented legacy projection, never the role key: a custom role
    # yields ``None``, so a direct add stores no legacy role and the invitation
    # path (which still stores a legacy string) refuses it explicitly.
    compat_value = legacy_role_value(granted_role, scope_type="organization")

    # An expired invitation no longer holds the address. Revoke it explicitly
    # before the duplicate check: the partial unique index cannot test expiry
    # itself (its predicate must be immutable), so the lifecycle transition is
    # what frees the address for a new invitation.
    now = timezone.now()
    unresolved = Invitation.objects.select_for_update().filter(
        organization=locked_organization,
        email=email,
        accepted_at__isnull=True,
        revoked_at__isnull=True,
    )
    expired_ids = [row.pk for row in unresolved if row.expires_at <= now]
    if expired_ids:
        Invitation.objects.filter(pk__in=expired_ids).update(
            revoked_at=now, updated_at=now
        )

    user = User.objects.filter(email__iexact=email).first()
    if user is not None and user.is_email_verified:
        if Membership.objects.filter(
            organization=locked_organization, user=user
        ).exists():
            raise ValidationError("That user is already a member of this organization.")
        membership = Membership.objects.create(
            organization=locked_organization,
            user=user,
            organization_role=granted_role,
            legacy_role=compat_value,
            membership_type=MembershipType.INTERNAL,
            is_active=True,
        )
        return ("membership", membership)

    # An account that has not verified the address is only an unproven claim on
    # it: whoever registered first would otherwise receive access intended for
    # the mailbox owner. Send the claim through the same invitation token as an
    # unknown address, so membership requires proof of the mailbox.
    if compat_value is None:
        # `Invitation.role` is still a 16-character legacy column with a
        # `member`/`admin` CHECK (migration plan §5.1), and it is mapped to a
        # role instance at acceptance. A custom role has no such value, so it is
        # refused here with a reason instead of failing on the column later.
        raise ValidationError(
            "Only a seeded organization role can be offered by invitation in this "
            "phase. Add an existing account directly to grant a custom role.",
            code="role_not_invitable",
        )
    if (
        Invitation.objects.pending()
        .filter(organization=locked_organization, email=email)
        .exists()
    ):
        raise ValidationError(
            "An invitation for that email address is already pending."
        )
    invitation = Invitation.objects.create(
        organization=locked_organization,
        email=email,
        role=granted_role.key,
        invited_by=invited_by,
    )
    return ("invitation", invitation)


@transaction.atomic
def remove_member(
    *, membership: Membership, acting_membership: Membership
) -> dict[str, list]:
    """Deactivate a membership and every assignment it carried.

    Guarantees at least one owner remains. The affected project and team ids are
    returned so the caller can report what was switched off; the rows are
    deactivated, never deleted, and nothing is restored when the person is
    re-invited later (design §5.5). ``membership_type`` is never written here.
    """
    from apps.projects.models import ProjectMembership
    from apps.teams.models import TeamMembership

    if membership.pk == acting_membership.pk:
        raise ValidationError("You cannot remove your own membership.")

    locked = (
        Membership.objects.select_for_update()
        .select_related("organization")
        .get(pk=membership.pk)
    )
    if locked.legacy_role == Role.OWNER:
        sibling_owners = (
            Membership.objects.active()
            .filter(organization_id=locked.organization_id, legacy_role=Role.OWNER)
            .exclude(pk=locked.pk)
            .exists()
        )
        if not sibling_owners:
            raise ValidationError("An organization must keep at least one owner.")

    affected = {
        "projects": list(
            ProjectMembership.objects.filter(
                user_id=locked.user_id,
                is_active=True,
                project__organization_id=locked.organization_id,
            ).values_list("project_id", flat=True)
        ),
        "teams": list(
            TeamMembership.objects.filter(
                user_id=locked.user_id,
                is_active=True,
                team__organization_id=locked.organization_id,
            ).values_list("team_id", flat=True)
        ),
    }

    locked.is_active = False
    # Revocation invalidates the tenant's authorization context (design §9.5,
    # requirement 11): the increment makes every session entry for this
    # organization stale, so a session that was open when the membership was
    # removed cannot be reused even if its ``is_active`` flag were flipped back
    # without a fresh sign-in. The counter is written with the state change.
    locked.authorization_version = F("authorization_version") + 1
    locked.save(update_fields=["is_active", "authorization_version", "updated_at"])
    # Revocation touches assignment flags only; the rows stay for audit and the
    # historical grant is never resurrected by a later re-invitation.
    ProjectMembership.objects.filter(
        user_id=locked.user_id,
        is_active=True,
        project__organization_id=locked.organization_id,
    ).update(is_active=False)
    TeamMembership.objects.filter(
        user_id=locked.user_id,
        is_active=True,
        team__organization_id=locked.organization_id,
    ).update(is_active=False)
    return affected


@transaction.atomic
def set_membership_role(*, membership: Membership, role, actor: User) -> Membership:
    """Change an existing membership's organization role, validated.

    The only supported role writer for an existing membership: it resolves the
    role against the tenant, checks the actor may grant it, refuses an external
    membership (which holds no organization role) and preserves the "at least one
    owner" invariant. It never writes ``membership_type``.
    """
    locked = (
        Membership.objects.select_for_update()
        .select_related("organization")
        .get(pk=membership.pk)
    )
    organization = locked.organization
    require_permission(actor, "organization.manage_members", organization=organization)
    if locked.membership_type != MembershipType.INTERNAL:
        raise ValidationError(
            "An external membership holds no organization role.",
            code="membership_external",
        )
    granted = require_grantable(actor, role, organization=organization)
    if locked.legacy_role == Role.OWNER and granted.key != Role.OWNER:
        remaining_owner = (
            Membership.objects.active()
            .filter(organization=organization, legacy_role=Role.OWNER)
            .exclude(pk=locked.pk)
            .exists()
        )
        if not remaining_owner:
            raise ValidationError("An organization must keep at least one owner.")
    locked.organization_role = granted
    # The projection, not the key: a custom role has no legacy representation
    # and every legacy reader must deny it (migration plan §5.4).
    locked.legacy_role = legacy_role_value(granted, scope_type="organization")
    locked.save(update_fields=["organization_role", "legacy_role", "updated_at"])
    return locked


@transaction.atomic
def convert_membership_type(
    *,
    membership: Membership,
    new_type: str,
    actor: User,
    reason: str,
    organization_role=None,
) -> dict[str, list] | None:
    """The authoritative membership-type transition (design §9.5).

    One transaction, one audit row, and the only supported writer of an existing
    membership's ``membership_type``. Every validation runs before the first
    mutation, so a rejected call deactivates no assignment, clears no role and
    writes no ``MembershipTransition``.

    Returns the revoked assignment ids, or ``None`` for a same-type no-op.
    """
    from apps.projects.models import ProjectMembership
    from apps.teams.models import TeamMembership

    if new_type not in {MembershipType.INTERNAL, MembershipType.EXTERNAL}:
        raise ValidationError(
            "Unknown membership type.", code="invalid_membership_type"
        )

    locked = (
        Membership.objects.select_for_update()
        .select_related("organization", "user")
        .get(pk=membership.pk)
    )
    previous = locked.membership_type
    require_permission(
        actor, "organization.manage_members", organization=locked.organization
    )
    if previous == new_type:
        # Authorized first, so an unauthorized caller cannot use this as a probe.
        return None
    if actor.pk == locked.user_id:
        raise ValidationError(
            "A membership cannot convert itself.", code="self_transition"
        )
    if not (reason or "").strip():
        raise ValidationError("A transition requires a reason.", code="reason_required")
    # Producing `external` is refused while the gate is closed; converting back
    # to internal is never gated, so a client can always be drained.
    require_external_rollout(new_type=new_type)

    granted_role = None
    if new_type == MembershipType.EXTERNAL:
        if organization_role is not None:
            raise ValidationError(
                "An internal → external conversion takes no role.",
                code="role_not_allowed",
            )
    else:
        # resolve_assignable_role inside require_grantable rejects a missing
        # role, a global template, another tenant's role, a wrong-scope role and
        # a deactivated role, and rule 3 rejects a role reaching beyond the actor.
        granted_role = require_grantable(
            actor, organization_role, organization=locked.organization
        )

    # Everything above validates; every write is below.
    # Rendered as strings so the JSON audit column stores exactly what a reader
    # sees, and the id lists stay comparable across a dump/restore.
    revoked = {
        "project_memberships": [
            str(pk)
            for pk in ProjectMembership.objects.filter(
                user_id=locked.user_id,
                is_active=True,
                project__organization_id=locked.organization_id,
            ).values_list("pk", flat=True)
        ],
        "team_memberships": [
            str(pk)
            for pk in TeamMembership.objects.filter(
                user_id=locked.user_id,
                is_active=True,
                team__organization_id=locked.organization_id,
            ).values_list("pk", flat=True)
        ],
    }
    ProjectMembership.objects.filter(pk__in=revoked["project_memberships"]).update(
        is_active=False
    )
    TeamMembership.objects.filter(pk__in=revoked["team_memberships"]).update(
        is_active=False
    )

    locked.membership_type = new_type
    locked.organization_role = granted_role
    locked.legacy_role = (
        legacy_role_value(granted_role, scope_type="organization")
        if granted_role is not None
        else None
    )
    # Database-side increment: two concurrent conversions cannot write the same
    # value, and the counter commits with the transition row.
    locked.authorization_version = F("authorization_version") + 1
    locked.save(
        update_fields=[
            "membership_type",
            "organization_role",
            "legacy_role",
            "authorization_version",
            "updated_at",
        ]
    )
    locked.refresh_from_db(fields=["authorization_version"])

    MembershipTransition.objects.create(
        membership=locked,
        organization=locked.organization,
        user=locked.user,
        actor=actor,
        previous_type=previous,
        new_type=new_type,
        granted_role=granted_role,
        revoked_assignments=revoked,
        reason=reason.strip(),
    )
    return revoked

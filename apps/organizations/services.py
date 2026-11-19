"""Organization use-cases that must stay transactionally consistent."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.access.services import provision_organization_roles
from apps.accounts.models import User

from .models import Invitation, Membership, Organization
from .roles import Role


@transaction.atomic
def create_organization(*, name: str, description: str, owner: User) -> Organization:
    """Create an organization, its first owner membership, and its roles.

    An organization with no owner would be unmanageable, and one without its
    Role instances could grant no role at all, so the organization, the owner
    membership and the provisioned instances are written in one transaction.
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
    Membership.objects.create(
        organization=organization, user=account, role=Role.OWNER, is_active=True
    )
    provision_organization_roles(organization=organization)
    return organization


@transaction.atomic
def add_or_invite_member(
    *,
    organization: Organization,
    email: str,
    role: str,
    invited_by: User,
) -> tuple[str, Membership | Invitation | None]:
    """Add an existing user directly, or create a pending invitation.

    Returns `("membership", obj)` or `("invitation", obj)` so the caller can
    report exactly what happened instead of guessing.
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
            organization=locked_organization, user=user, role=role, is_active=True
        )
        return ("membership", membership)

    # An account that has not verified the address is only an unproven claim on
    # it: whoever registered first would otherwise receive access intended for
    # the mailbox owner. Send the claim through the same invitation token as an
    # unknown address, so membership requires proof of the mailbox.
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
        role=role,
        invited_by=invited_by,
    )
    return ("invitation", invitation)


@transaction.atomic
def remove_member(*, membership: Membership, acting_membership: Membership) -> None:
    """Deactivate a membership while guaranteeing at least one owner remains."""
    if membership.role == Role.OWNER:
        sibling_owners = (
            Membership.objects.active()
            .filter(organization=membership.organization, role=Role.OWNER)
            .exclude(pk=membership.pk)
            .exists()
        )
        if not sibling_owners:
            raise ValidationError("An organization must keep at least one owner.")
    if membership.pk == acting_membership.pk:
        raise ValidationError("You cannot remove your own membership.")
    membership.is_active = False
    membership.save(update_fields=["is_active", "updated_at"])

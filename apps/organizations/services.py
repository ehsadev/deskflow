"""Organization use-cases that must stay transactionally consistent."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.accounts.models import User

from .models import Invitation, Membership, Organization
from .roles import Role


@transaction.atomic
def create_organization(*, name: str, description: str, owner: User) -> Organization:
    """Create an organization and its first owner membership atomically.

    An organization with no owner would be unmanageable, so both rows are
    written inside one transaction.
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

    user = User.objects.filter(email__iexact=email).first()
    if user is not None and user.is_email_verified:
        if Membership.objects.filter(organization=organization, user=user).exists():
            raise ValidationError("That user is already a member of this organization.")
        membership = Membership.objects.create(
            organization=organization, user=user, role=role, is_active=True
        )
        return ("membership", membership)

    # An account that has not verified the address is only an unproven claim on
    # it: whoever registered first would otherwise receive access intended for
    # the mailbox owner. Send the claim through the same invitation token as an
    # unknown address, so membership requires proof of the mailbox.
    if (
        Invitation.objects.pending()
        .filter(organization=organization, email=email)
        .exists()
    ):
        raise ValidationError(
            "An invitation for that email address is already pending."
        )
    invitation = Invitation.objects.create(
        organization=organization,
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

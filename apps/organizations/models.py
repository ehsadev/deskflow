"""Organization domain models.

Every other domain object in DeskFlow belongs to exactly one organization.
`OrganizationScopedQuerySet` and the authorization helpers in
`apps.organizations.permissions` are the two mechanisms that keep data isolated
between tenants.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone
from django.utils.text import slugify

from apps.core.identifiers import uuid7
from apps.core.models import TimeStampedModel

from .roles import Role


class OrganizationQuerySet(models.QuerySet["Organization"]):
    def active(self) -> "OrganizationQuerySet":
        return self.filter(is_active=True)


class Organization(TimeStampedModel):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_organizations",
    )

    objects = OrganizationQuerySet.as_manager()

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(name=""),
                name="organization_name_not_empty",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs) -> None:
        if not self.slug:
            self.slug = self._generate_unique_slug(self.name)
        super().save(*args, **kwargs)

    @staticmethod
    def _generate_unique_slug(name: str) -> str:
        base = slugify(name)[:120] or "organization"
        candidate = base
        suffix = 1
        while Organization.objects.filter(slug=candidate).exists():
            suffix += 1
            candidate = f"{base}-{suffix}"
        return candidate


class MembershipQuerySet(models.QuerySet["Membership"]):
    def active(self) -> "MembershipQuerySet":
        return self.filter(is_active=True, organization__is_active=True)

    def for_user(self, user) -> "MembershipQuerySet":
        return self.filter(user=user)

    def with_role(self) -> "MembershipQuerySet":
        return self.select_related("organization", "user")


class Membership(TimeStampedModel):
    """Links a user to an organization with a role.

    A user may belong to several organizations; the pair is unique.
    """

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MEMBER)
    is_active = models.BooleanField(default=True)

    objects = MembershipQuerySet.as_manager()

    class Meta:
        ordering = ["organization__name", "user__email"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "user"],
                name="unique_membership_per_organization",
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=[r.value for r in Role]),
                name="membership_role_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["user", "is_active"], name="membership_user_active_idx"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} in {self.organization} ({self.get_role_display()})"

    @property
    def can_manage_members(self) -> bool:
        from .roles import role_at_least

        return role_at_least(self.role, Role.ADMIN)

    @property
    def is_owner(self) -> bool:
        return self.role == Role.OWNER

    def clean(self) -> None:
        if self.organization_id and not self.organization.is_active:
            raise ValidationError("Cannot add members to an inactive organization.")


class InvitationQuerySet(models.QuerySet["Invitation"]):
    def unresolved(self) -> "InvitationQuerySet":
        """Rows that still occupy the partial unique constraint.

        This is exactly the predicate of
        ``unique_pending_invitation_per_email``: an invitation is "unresolved"
        until it is accepted or revoked. Expired rows stay here until the
        invitation service moves them to ``revoked``; a partial index predicate
        cannot depend on the current time because PostgreSQL requires
        immutable expressions.
        """
        return self.filter(accepted_at__isnull=True, revoked_at__isnull=True)

    def pending(self) -> "InvitationQuerySet":
        """Invitations a recipient can still accept right now.

        Expired rows are excluded even before they are formally revoked, so no
        caller can mistake them for live invitations.
        """
        return self.unresolved().filter(expires_at__gt=timezone.now())


class Invitation(TimeStampedModel):
    """A pending offer to join an organization, addressed by email."""

    DEFAULT_TTL = timedelta(days=14)

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="invitations",
    )
    email = models.EmailField()
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MEMBER)
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sent_invitations",
    )
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    objects = InvitationQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "email"],
                condition=models.Q(accepted_at__isnull=True, revoked_at__isnull=True),
                name="unique_pending_invitation_per_email",
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=[r.value for r in Role]),
                name="invitation_role_valid",
            ),
        ]

    def __str__(self) -> str:
        return f"Invitation for {self.email} to {self.organization}"

    def save(self, *args, **kwargs) -> None:
        if not self.expires_at:
            self.expires_at = timezone.now() + self.DEFAULT_TTL
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    def revoke(self, *, at=None) -> None:
        """End this invitation's claim on the address.

        Revoking is terminal: an accepted or revoked invitation is never
        actionable again, and the partial unique constraint no longer sees it.
        """
        self.revoked_at = at or timezone.now()
        self.save(update_fields=["revoked_at", "updated_at"])

    @property
    def is_actionable(self) -> bool:
        return (
            self.accepted_at is None and self.revoked_at is None and not self.is_expired
        )

    def accept(self, user) -> Membership:
        """Consume the invitation and create the membership atomically.

        Membership requires both a matching address and a verified one. The
        invitation link is shared by the inviter rather than delivered to the
        mailbox by the application, so holding the token does not prove the
        account owner controls the address.
        """
        if not self.is_actionable:
            raise ValidationError("This invitation is no longer valid.")
        if user.email.lower() != self.email.lower():
            raise ValidationError(
                "This invitation was issued to a different email address."
            )
        if not user.is_email_verified:
            raise ValidationError(
                "Verify your email address before accepting this invitation."
            )

        with transaction.atomic():
            locked = Invitation.objects.select_for_update().get(pk=self.pk)
            if not locked.is_actionable:
                raise ValidationError("This invitation is no longer valid.")
            # Lock the account row and re-read both the address and its proof:
            # the caller may hold a stale instance, and an email change could
            # land between the checks above and membership creation.
            account = get_user_model().objects.select_for_update().get(pk=user.pk)
            if account.email.lower() != locked.email.lower():
                raise ValidationError(
                    "This invitation was issued to a different email address."
                )
            if not account.is_email_verified:
                raise ValidationError(
                    "Verify your email address before accepting this invitation."
                )
            membership, _ = Membership.objects.get_or_create(
                organization=locked.organization,
                user=account,
                defaults={"role": locked.role},
            )
            if not membership.is_active:
                membership.is_active = True
                membership.role = locked.role
                membership.save(update_fields=["is_active", "role", "updated_at"])
            locked.accepted_at = timezone.now()
            locked.save(update_fields=["accepted_at", "updated_at"])
        return membership

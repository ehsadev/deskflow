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
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone
from django.utils.text import slugify

from apps.core.identifiers import uuid7
from apps.core.models import TimeStampedModel

from .roles import Role


class OrganizationQuerySet(models.QuerySet["Organization"]):
    def active(self) -> OrganizationQuerySet:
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
    def active(self) -> MembershipQuerySet:
        return self.filter(is_active=True, organization__is_active=True)

    def for_user(self, user) -> MembershipQuerySet:
        return self.filter(user=user)

    def with_role(self) -> MembershipQuerySet:
        return self.select_related("organization", "user")


class MembershipType(models.TextChoices):
    """Whether a membership is an internal colleague or an external client.

    Not a form field: the type of an existing membership changes only through
    ``convert_membership_type`` (design §9.5).
    """

    INTERNAL = "internal", "Internal"
    EXTERNAL = "external", "External"


class Membership(TimeStampedModel):
    """Links a user to an organization with a role.

    A user may belong to several organizations; the pair is unique. An internal
    membership carries exactly one organization role; an external membership
    carries none, so its organization permission set is empty by construction.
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
    # Compatibility window (migration plan §5.2): the legacy string column is
    # retained, nullable, until Phase 8. It is not the authorization source of
    # record, but the Phase 3 legacy code paths still read it and the reverse
    # migration restores it.
    legacy_role = models.CharField(
        max_length=16, choices=Role.choices, null=True, blank=True
    )
    organization_role = models.ForeignKey(
        "access.Role",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="organization_memberships",
        help_text="NULL for an external membership only; never a global template.",
    )
    membership_type = models.CharField(
        max_length=16,
        choices=MembershipType.choices,
        default=MembershipType.INTERNAL,
    )
    authorization_version = models.PositiveIntegerField(default=0)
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
                condition=models.Q(
                    membership_type__in=[
                        MembershipType.INTERNAL,
                        MembershipType.EXTERNAL,
                    ]
                ),
                name="membership_type_valid",
            ),
            # Row-local, so PostgreSQL can hold it: internal requires a role,
            # external forbids one. The cross-table half (tenant ownership,
            # exact scope, active) is clean() + the services.
            models.CheckConstraint(
                condition=models.Q(
                    membership_type=MembershipType.EXTERNAL,
                    organization_role__isnull=True,
                )
                | models.Q(
                    membership_type=MembershipType.INTERNAL,
                    organization_role__isnull=False,
                ),
                name="membership_role_matches_type",
            ),
            # The compatibility column may hold a documented legacy value or
            # nothing at all — never a role key (migration plan §5.4). Without
            # this, a custom key could enter the column an old reader trusts.
            models.CheckConstraint(
                condition=models.Q(legacy_role__isnull=True)
                | models.Q(legacy_role__in=["owner", "admin", "member"]),
                name="membership_legacy_role_representable",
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
    def role(self) -> str | None:
        """Deprecated compatibility alias for the legacy string column.

        The value is the documented legacy projection, not the role's key
        (`apps.access.legacy`): a custom role, the ``observer`` preset and an
        external membership all read ``None`` here, so every legacy reader denies
        them. Phase 6 replaces these readers with resolved permissions and Phase
        8 removes the column.
        """
        return self.legacy_role

    def get_role_display(self) -> str:
        """The role's name, or the legacy label while the role is unresolved."""
        if self.organization_role_id:
            return self.organization_role.name
        if self.legacy_role:
            return self.get_legacy_role_display()
        return "No organization role"

    @property
    def can_manage_members(self) -> bool:
        """Legacy rank check, kept until Phase 6 switches to permissions."""
        from .roles import role_at_least

        return role_at_least(self.legacy_role, Role.ADMIN)

    @property
    def is_owner(self) -> bool:
        return self.legacy_role == Role.OWNER

    def clean(self) -> None:
        if self.organization_id and not self.organization.is_active:
            raise ValidationError("Cannot add members to an inactive organization.")
        if (
            self.membership_type == MembershipType.INTERNAL
            and self.organization_role_id is None
        ):
            raise ValidationError(
                {"organization_role": "An internal membership requires a role."}
            )
        if (
            self.membership_type == MembershipType.EXTERNAL
            and self.organization_role_id is not None
        ):
            raise ValidationError(
                {"organization_role": "An external membership holds no role."}
            )
        if self.organization_role_id is not None:
            role = self.organization_role
            if role.organization_id is None:
                raise ValidationError(
                    {
                        "organization_role": (
                            "A System Role template is a definition and cannot be "
                            "assigned."
                        )
                    }
                )
            if role.organization_id != self.organization_id:
                raise ValidationError(
                    {"organization_role": "The role belongs to another organization."}
                )
            if role.scope_type != "organization":
                raise ValidationError(
                    {"organization_role": "The role is not organization-scoped."}
                )
            if not role.is_active:
                raise ValidationError(
                    {"organization_role": "A deactivated role cannot be assigned."}
                )

    def save(self, *args, **kwargs) -> None:
        """Keep the compatibility column in step during a rolling restart.

        Only when ``ACCESS_ROLE_DUAL_WRITE`` is on, so the default path issues no
        extra query. The services write the projection explicitly either way;
        this exists for an older process still serving writes. The value is the
        documented legacy projection, never ``role.key``, and ``None`` clears a
        stale privileged value so a demotion cannot leave ``owner`` behind.
        """
        if settings.ACCESS_ROLE_DUAL_WRITE:
            from apps.access.legacy import legacy_role_value

            projection = legacy_role_value(
                self.organization_role, scope_type="organization"
            )
            if projection != self.legacy_role:
                self.legacy_role = projection
                update_fields = kwargs.get("update_fields")
                if update_fields is not None and "legacy_role" not in update_fields:
                    kwargs["update_fields"] = [*update_fields, "legacy_role"]
        super().save(*args, **kwargs)


class MembershipTransition(TimeStampedModel):
    """Append-only audit record for a membership-type transition.

    One row per authorized transition, written in the same transaction as the
    type change (design §5.12). Rows are never updated or deleted; the revoked
    assignment ids are what answer "why did this client lose access, and who did
    it?".
    """

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    membership = models.ForeignKey(
        Membership,
        on_delete=models.PROTECT,
        related_name="transitions",
    )
    # Denormalized so the history is queryable without a join through a row a
    # later edit could change.
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="membership_transitions",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="membership_transitions",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="performed_membership_transitions",
    )
    granted_role = models.ForeignKey(
        "access.Role",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="granted_transitions",
        help_text="Set only for external → internal; NULL when converting out.",
    )
    previous_type = models.CharField(max_length=16, choices=MembershipType.choices)
    new_type = models.CharField(max_length=16, choices=MembershipType.choices)
    revoked_assignments = models.JSONField(default=dict, blank=True)
    reason = models.TextField()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    previous_type__in=[
                        MembershipType.INTERNAL,
                        MembershipType.EXTERNAL,
                    ],
                    new_type__in=[
                        MembershipType.INTERNAL,
                        MembershipType.EXTERNAL,
                    ],
                ),
                name="membership_transition_type_valid",
            ),
            models.CheckConstraint(
                condition=~models.Q(previous_type=models.F("new_type")),
                name="membership_transition_changes_type",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    new_type=MembershipType.EXTERNAL,
                    granted_role__isnull=True,
                )
                | models.Q(
                    new_type=MembershipType.INTERNAL,
                    granted_role__isnull=False,
                ),
                name="membership_transition_granted_role_matches_type",
            ),
            models.CheckConstraint(
                condition=~models.Q(reason=""),
                name="membership_transition_reason_not_empty",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.membership_id}: {self.previous_type} → {self.new_type}"


class InvitationQuerySet(models.QuerySet["Invitation"]):
    def unresolved(self) -> InvitationQuerySet:
        """Rows that still occupy the partial unique constraint.

        This is exactly the predicate of
        ``unique_pending_invitation_per_email``: an invitation is "unresolved"
        until it is accepted or revoked. Expired rows stay here until the
        invitation service moves them to ``revoked``; a partial index predicate
        cannot depend on the current time because PostgreSQL requires
        immutable expressions.
        """
        return self.filter(accepted_at__isnull=True, revoked_at__isnull=True)

    def pending(self) -> InvitationQuerySet:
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
    # `owner` is not offerable (AC-16): ownership is transferred through an
    # explicit action, never created by accepting an invitation.
    role = models.CharField(
        max_length=16,
        choices=[
            (Role.MEMBER, "Member"),
            (Role.ADMIN, "Administrator"),
        ],
        default=Role.MEMBER,
    )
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
                condition=models.Q(role__in=[Role.MEMBER, Role.ADMIN]),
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

    def _raise_if_not_actionable(self) -> None:
        """Typed refusal for a consumed, revoked or expired invitation."""
        if self.accepted_at is not None:
            raise ValidationError(
                "This invitation is no longer valid.", code="invitation_consumed"
            )
        if self.revoked_at is not None:
            raise ValidationError(
                "This invitation is no longer valid.", code="invitation_revoked"
            )
        if self.is_expired:
            raise ValidationError(
                "This invitation is no longer valid.", code="invitation_expired"
            )

    def _revalidated_inviter(self):
        """The persisted inviter, re-checked for current grant authority.

        The invitee's authentication proves identity only. Holding a token never
        confers ``organization.manage_members``, and there is no fallback to the
        invitee's permissions, to another administrator or to a lesser role
        (design §9.7).
        """
        from apps.access.services import organization_permission_codes

        if self.invited_by_id is None:
            raise ValidationError(
                "The inviter is no longer available.", code="inviter_missing"
            )
        inviter = get_user_model().objects.filter(pk=self.invited_by_id).first()
        if inviter is None:
            raise ValidationError(
                "The inviter is no longer available.", code="inviter_missing"
            )
        if not inviter.is_active:
            raise ValidationError(
                "The inviter's account is inactive.", code="inviter_inactive"
            )
        inviter_membership = (
            Membership.objects.filter(
                organization_id=self.organization_id,
                user=inviter,
                is_active=True,
                membership_type=MembershipType.INTERNAL,
            )
            .only("pk")
            .first()
        )
        if inviter_membership is None:
            raise ValidationError(
                "The inviter is no longer a member of this organization.",
                code="inviter_not_member",
            )
        codes = organization_permission_codes(
            user=inviter, organization=self.organization
        )
        if "organization.manage_members" not in codes:
            raise ValidationError(
                "The inviter can no longer manage members.",
                code="inviter_not_permitted",
            )
        return inviter

    def _granted_role(self):
        """Resolve and validate the invitation's role against the inviter."""
        from apps.access.services import (
            require_grantable,
            resolve_assignable_role,
            role_instance_for_key,
        )

        inviter = self._revalidated_inviter()
        candidate = role_instance_for_key(organization=self.organization, key=self.role)
        try:
            role = resolve_assignable_role(
                candidate,
                organization=self.organization,
                scope_type="organization",
            )
        except ValidationError as exc:
            raise ValidationError(
                "The role on this invitation is no longer assignable.",
                code="role_not_assignable",
            ) from exc
        try:
            require_grantable(inviter, role, organization=self.organization)
        except PermissionDenied as exc:  # pragma: no cover - defensive
            raise ValidationError(
                "The inviter can no longer grant this role.",
                code="role_not_grantable",
            ) from exc
        except ValidationError as exc:
            raise ValidationError(
                "The inviter can no longer grant this role.",
                code="role_not_grantable",
            ) from exc
        return role

    def accept(self, user, session=None) -> Membership:
        """Consume the invitation and create the membership atomically.

        Membership requires both a matching address and a verified one. The
        invitation link is shared by the inviter rather than delivered to the
        mailbox by the application, so holding the token does not prove the
        account owner controls the address.

        The membership, the session mutation and the session row are three
        separate writes in that order (design §9.5): the version entry is
        validated inside this transaction, scheduled with ``on_commit`` and
        assigned in memory only after the outermost commit. ``session`` is passed
        by the view; a caller without one simply establishes no entry, which is
        the documented fail-closed state rather than a silent repair.
        """
        from .session import add_authorization_version

        self._raise_if_not_actionable()
        if user.email.lower() != self.email.lower():
            raise ValidationError(
                "This invitation was issued to a different email address.",
                code="invitation_email_mismatch",
            )
        if not user.is_email_verified:
            raise ValidationError(
                "Verify your email address before accepting this invitation.",
                code="invitation_email_unverified",
            )

        with transaction.atomic():
            locked = Invitation.objects.select_for_update().get(pk=self.pk)
            locked._raise_if_not_actionable()
            # Lock the account row and re-read both the address and its proof:
            # the caller may hold a stale instance, and an email change could
            # land between the checks above and membership creation.
            account = get_user_model().objects.select_for_update().get(pk=user.pk)
            if account.email.lower() != locked.email.lower():
                raise ValidationError(
                    "This invitation was issued to a different email address.",
                    code="invitation_email_mismatch",
                )
            if not account.is_email_verified:
                raise ValidationError(
                    "Verify your email address before accepting this invitation.",
                    code="invitation_email_unverified",
                )
            organization = locked.organization
            if not organization.is_active:
                raise ValidationError(
                    "This organization is inactive.", code="organization_inactive"
                )
            role = locked._granted_role()

            existing = (
                Membership.objects.select_for_update()
                .filter(organization=organization, user=account)
                .first()
            )
            if (
                existing is not None
                and existing.membership_type == MembershipType.EXTERNAL
            ):
                # Never a transition writer: converting here would grant a token
                # holder a type change without manage_members, without
                # require_grantable and without an audit row. The invitation is
                # not consumed, so it stays actionable or revocable.
                raise ValidationError(
                    "That account is an external member of this organization. "
                    "An administrator must convert the membership first.",
                    code="membership_external",
                )

            # The compatibility value is the documented projection, never the
            # role key: an invitation may only carry a legacy-representable role
            # (its own column still stores one), so this is `owner`/`admin`/
            # `member` or `None`, and never a 64-character key.
            from apps.access.legacy import legacy_role_value

            compat_value = legacy_role_value(role, scope_type="organization")

            authorization_changed = False
            if existing is None:
                membership = Membership.objects.create(
                    organization=organization,
                    user=account,
                    organization_role=role,
                    legacy_role=compat_value,
                    membership_type=MembershipType.INTERNAL,
                    is_active=True,
                )
                authorization_changed = True
            elif not existing.is_active:
                existing.is_active = True
                existing.organization_role = role
                existing.legacy_role = compat_value
                existing.membership_type = MembershipType.INTERNAL
                existing.save(
                    update_fields=[
                        "is_active",
                        "organization_role",
                        "legacy_role",
                        "membership_type",
                        "updated_at",
                    ]
                )
                membership = existing
                authorization_changed = True
            else:
                # Already an active internal member: idempotent success. No
                # authorization state changed, so no entry is written and the
                # invitation is consumed.
                membership = existing

            locked.accepted_at = timezone.now()
            locked.save(update_fields=["accepted_at", "updated_at"])

            if authorization_changed and session is not None:
                add_authorization_version(session, membership)
        return membership

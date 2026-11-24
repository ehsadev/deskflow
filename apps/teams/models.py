from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from apps.access.legacy import TEAM_LEGACY_ROLE_BY_KEY as LEGACY_TEAM_ROLE_BY_KEY
from apps.access.legacy import legacy_role_value
from apps.core.identifiers import uuid7
from apps.core.models import TimeStampedModel


class TeamRole(models.TextChoices):
    MANAGER = "manager", "Manager"
    MEMBER = "member", "Member"


#: The Phase 3 backfill mapping (migration plan §5.1), re-exported from the one
#: authoritative projection so a write keeps the compatibility column valid.
#: See `apps.access.legacy`: a custom role has no entry and projects to ``NULL``.
TEAM_LEGACY_ROLE_BY_KEY: dict[str, str] = LEGACY_TEAM_ROLE_BY_KEY


class TeamQuerySet(models.QuerySet["Team"]):
    def visible_to(self, context) -> TeamQuerySet:
        """Teams this authorization context is admitted to (design §8.1)."""
        from apps.access.policies import apply_team_policy

        return apply_team_policy(self, context)


class Team(TimeStampedModel):
    """A group of colleagues inside one organization."""

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="teams",
    )
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_teams",
    )

    objects = TeamQuerySet.as_manager()

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"],
                name="unique_team_name_per_organization",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class TeamMembershipQuerySet(models.QuerySet["TeamMembership"]):
    def active(self) -> TeamMembershipQuerySet:
        return self.filter(is_active=True)


class TeamMembership(TimeStampedModel):
    """A person's place on one team, carried by a team-scoped role.

    Only internal members may hold one: an external (client) membership can
    never climb into project or task access through a team, so the service
    refuses the row and the Phase 6 resolver ignores team grants for external
    members.
    """

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="team_memberships",
    )
    # Compatibility window (migration plan §5.3): retained until Phase 8.
    legacy_role = models.CharField(
        max_length=16, choices=TeamRole.choices, null=True, blank=True
    )
    role = models.ForeignKey(
        "access.Role",
        on_delete=models.PROTECT,
        related_name="team_memberships",
        help_text="An active, team-scoped role owned by the team's organization.",
    )
    is_active = models.BooleanField(default=True)

    objects = TeamMembershipQuerySet.as_manager()

    class Meta:
        ordering = ["user__email"]
        constraints = [
            models.UniqueConstraint(
                fields=["team", "user"], name="unique_team_membership"
            ),
            # The compatibility column may hold a documented legacy value or
            # nothing at all — never a role key (migration plan §5.4).
            models.CheckConstraint(
                condition=models.Q(legacy_role__isnull=True)
                | models.Q(legacy_role__in=["manager", "member"]),
                name="team_membership_legacy_role_representable",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} in {self.team}"

    def get_role_display(self) -> str:
        """The role's name, for templates and messages."""
        if self.role_id:
            return self.role.name
        return self.get_legacy_role_display() if self.legacy_role else "No role"

    def clean(self) -> None:
        """A team member must be an active **internal** organization member.

        And the role must be an active, team-scoped role owned by the team's
        organization — never a global template.
        """
        if not (self.team_id and self.user_id):
            return
        from apps.organizations.models import Membership

        belongs = (
            Membership.objects.active()
            .filter(
                organization_id=self.team.organization_id,
                user_id=self.user_id,
                membership_type="internal",
            )
            .exists()
        )
        if not belongs:
            raise ValidationError(
                "Team members must be active members of the organization."
            )
        if not self.role_id:
            return
        role = self.role
        if role.organization_id is None:
            raise ValidationError(
                {"role": "A System Role template is never assignable."}
            )
        if role.organization_id != self.team.organization_id:
            raise ValidationError({"role": "The role belongs to another organization."})
        if role.scope_type != "team":
            raise ValidationError({"role": "The role is not team-scoped."})
        if not role.is_active:
            raise ValidationError({"role": "A deactivated role cannot be assigned."})

    def save(self, *args, **kwargs) -> None:
        """Keep the compatibility column in step only during a rolling restart.

        Like the project assignment: the projection, never the key, and ``None``
        clears a stale privileged value rather than leaving the old role behind.
        """
        from django.conf import settings as django_settings

        if django_settings.ACCESS_ROLE_DUAL_WRITE:
            projection = legacy_role_value(self.role, scope_type="team")
            if projection != self.legacy_role:
                self.legacy_role = projection
                update_fields = kwargs.get("update_fields")
                if update_fields is not None and "legacy_role" not in update_fields:
                    kwargs["update_fields"] = [*update_fields, "legacy_role"]
        super().save(*args, **kwargs)

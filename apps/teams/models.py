from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from apps.core.identifiers import uuid7
from apps.core.models import TimeStampedModel


class TeamRole(models.TextChoices):
    MANAGER = "manager", "Manager"
    MEMBER = "member", "Member"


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


class TeamMembership(TimeStampedModel):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="team_memberships",
    )
    role = models.CharField(
        max_length=16, choices=TeamRole.choices, default=TeamRole.MEMBER
    )

    class Meta:
        ordering = ["user__email"]
        constraints = [
            models.UniqueConstraint(
                fields=["team", "user"], name="unique_team_membership"
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=[r.value for r in TeamRole]),
                name="team_membership_role_valid",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} in {self.team}"

    def clean(self) -> None:
        """A team member must already belong to the owning organization."""
        if not self.team_id or not self.user_id:
            return
        from apps.organizations.models import Membership

        belongs = (
            Membership.objects.active()
            .filter(organization_id=self.team.organization_id, user_id=self.user_id)
            .exists()
        )
        if not belongs:
            raise ValidationError(
                "Team members must be active members of the organization."
            )

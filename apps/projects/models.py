from __future__ import annotations

from django.conf import settings
from django.db import models

from apps.core.identifiers import uuid7
from apps.core.models import TimeStampedModel


class ProjectStatus(models.TextChoices):
    PLANNED = "planned", "Planned"
    ACTIVE = "active", "Active"
    ON_HOLD = "on_hold", "On hold"
    COMPLETED = "completed", "Completed"
    ARCHIVED = "archived", "Archived"


# A closed project keeps its existing tasks editable, but accepts no new ones.
CLOSED_PROJECT_STATUSES: tuple[str, ...] = (
    ProjectStatus.COMPLETED,
    ProjectStatus.ARCHIVED,
)
OPEN_PROJECT_STATUSES: tuple[str, ...] = tuple(
    status.value
    for status in ProjectStatus
    if status.value not in CLOSED_PROJECT_STATUSES
)


class ProjectRole(models.TextChoices):
    LEAD = "lead", "Lead"
    MEMBER = "member", "Member"


class Project(TimeStampedModel):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="projects",
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    status = models.CharField(
        max_length=16, choices=ProjectStatus.choices, default=ProjectStatus.PLANNED
    )
    team = models.ForeignKey(
        "teams.Team",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="projects",
    )
    start_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_projects",
    )
    members = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through="ProjectMembership",
        related_name="projects",
        blank=True,
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"],
                name="unique_project_name_per_organization",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=[s.value for s in ProjectStatus]),
                name="project_status_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status"], name="project_org_status_idx"
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def clean(self) -> None:
        from django.core.exceptions import ValidationError

        if self.team_id and self.team.organization_id != self.organization_id:
            raise ValidationError(
                {"team": "The team must belong to the same organization."}
            )
        if self.start_date and self.due_date and self.due_date < self.start_date:
            raise ValidationError(
                {"due_date": "Due date cannot precede the start date."}
            )


class ProjectTeam(TimeStampedModel):
    """A Team's participation in a Project.

    ``Project.team`` is retained, read-only, while the migration is in flight;
    this join is the durable relationship and lets one project involve more
    than one team.
    """

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="team_links",
    )
    team = models.ForeignKey(
        "teams.Team",
        on_delete=models.CASCADE,
        related_name="project_links",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "team"], name="unique_project_team"
            ),
        ]
        indexes = [
            models.Index(fields=["team", "project"], name="projectteam_team_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.team} on {self.project}"

    def clean(self) -> None:
        """The pair must not cross organizations.

        The invariant spans two tables, so PostgreSQL cannot express it as a
        CHECK constraint; ``clean()`` and the service that creates the link
        own it.
        """
        from django.core.exceptions import ValidationError

        if not (self.project_id and self.team_id):
            return
        if self.team.organization_id != self.project.organization_id:
            raise ValidationError(
                {"team": "The team must belong to the same organization."}
            )


class ProjectMembership(TimeStampedModel):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="memberships"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="project_memberships",
    )
    role = models.CharField(
        max_length=16, choices=ProjectRole.choices, default=ProjectRole.MEMBER
    )

    class Meta:
        ordering = ["user__email"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "user"], name="unique_project_membership"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} on {self.project}"

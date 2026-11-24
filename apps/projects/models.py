from __future__ import annotations

from django.conf import settings
from django.db import models

from apps.access.legacy import PROJECT_LEGACY_ROLE_BY_KEY as LEGACY_PROJECT_ROLE_BY_KEY
from apps.access.legacy import legacy_role_value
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


#: The Phase 3 backfill mapping (migration plan §5.1), re-exported from the one
#: authoritative projection so a write keeps the compatibility column valid.
#: See `apps.access.legacy`: a custom role has no entry and projects to ``NULL``.
PROJECT_LEGACY_ROLE_BY_KEY: dict[str, str] = LEGACY_PROJECT_ROLE_BY_KEY


class ProjectQuerySet(models.QuerySet["Project"]):
    def visible_to(self, context) -> ProjectQuerySet:
        """Projects this authorization context is admitted to (design §8.1)."""
        from apps.access.policies import apply_project_policy

        return apply_project_policy(self, context)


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

    objects = ProjectQuerySet.as_manager()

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

    def save(self, *args, **kwargs) -> None:
        """Mirror the compatibility column into the durable ``ProjectTeam`` link.

        ``Project.team`` is retained until Phase 8 (migration plan §6.1) and is
        still the column the project form and API write. The join is the
        authoritative many-to-many relationship, so a write that names a team
        must leave a link an existing task can point at. This never *removes* a
        link: a previous link may be a deliberate second-team association, and
        nothing in the schema can tell the two apart. A cross-organization pair
        is not mirrored — ``clean()`` refuses it on the service paths, and a
        bypassing write must not create a link across tenants.

        ``update_fields`` is honoured: a save that did not persist ``team`` must
        not mirror an in-memory value the database does not hold, or a stale
        instance could resurrect a link that ``disconnect_team_from_project()``
        removed (migration plan §6.10).
        """
        update_fields = kwargs.get("update_fields")
        team_persisted = update_fields is None or "team" in update_fields
        super().save(*args, **kwargs)
        if not team_persisted:
            return
        team_id = self.team_id
        if not (team_id and self.organization_id):
            return
        if self.team.organization_id != self.organization_id:
            return
        ProjectTeam.objects.get_or_create(project_id=self.pk, team_id=team_id)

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


class ProjectMembershipQuerySet(models.QuerySet["ProjectMembership"]):
    def active(self) -> ProjectMembershipQuerySet:
        return self.filter(is_active=True)


class ProjectMembership(TimeStampedModel):
    """A person's admission to one project, carried by a project-scoped role.

    The row is the only way into a project. ``role`` is an organization-owned
    ``access.Role`` of scope ``project``; a global template, another tenant's
    role, a wrong-scope role and a deactivated role are refused by
    ``apps.projects.services`` and by ``clean()``.

    ``is_active`` replaces deletion so revocation is auditable: a revoked row
    stays and is never silently reactivated by a membership change.
    """

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="memberships"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="project_memberships",
    )
    # Compatibility window (migration plan §5.3): the legacy string survives
    # until Phase 8, nullable because it is no longer the source of record.
    legacy_role = models.CharField(
        max_length=16, choices=ProjectRole.choices, null=True, blank=True
    )
    role = models.ForeignKey(
        "access.Role",
        on_delete=models.PROTECT,
        related_name="project_memberships",
        help_text="An active, project-scoped role owned by the project's organization.",
    )
    is_active = models.BooleanField(default=True)

    objects = ProjectMembershipQuerySet.as_manager()

    class Meta:
        ordering = ["user__email"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "user"], name="unique_project_membership"
            ),
            # The compatibility column may hold a documented legacy value or
            # nothing at all — never a role key (migration plan §5.4).
            models.CheckConstraint(
                condition=models.Q(legacy_role__isnull=True)
                | models.Q(legacy_role__in=["lead", "member"]),
                name="project_membership_legacy_role_representable",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} on {self.project}"

    def get_role_display(self) -> str:
        """The role's name, for templates and messages."""
        if self.role_id:
            return self.role.name
        return self.get_legacy_role_display() if self.legacy_role else "No role"

    def clean(self) -> None:
        """Structural invariants; the service adds the external allowlist.

        The cross-table checks (tenant ownership, exact scope, activity) cannot
        be a database constraint, so they live here and in the assigning
        service, and the Phase 6 resolver re-checks them at read time.
        """
        from django.core.exceptions import ValidationError

        if not (self.project_id and self.role_id):
            return
        role = self.role
        if role.organization_id is None:
            raise ValidationError(
                {"role": "A System Role template is never assignable."}
            )
        if role.organization_id != self.project.organization_id:
            raise ValidationError({"role": "The role belongs to another organization."})
        if role.scope_type != "project":
            raise ValidationError({"role": "The role is not project-scoped."})
        if not role.is_active:
            raise ValidationError({"role": "A deactivated role cannot be assigned."})

    def save(self, *args, **kwargs) -> None:
        """Keep the compatibility column in step only during a rolling restart.

        The value is the documented projection, never the role key, and ``None``
        clears a stale privileged value: demoting a lead to a role the legacy
        vocabulary cannot express must not leave ``lead`` behind for an old
        reader. The projection also refuses a template, a wrong-scope role and a
        custom role, so nothing unrepresentable is ever stored.
        """
        from django.conf import settings as django_settings

        if django_settings.ACCESS_ROLE_DUAL_WRITE:
            projection = legacy_role_value(self.role, scope_type="project")
            if projection != self.legacy_role:
                self.legacy_role = projection
                update_fields = kwargs.get("update_fields")
                if update_fields is not None and "legacy_role" not in update_fields:
                    kwargs["update_fields"] = [*update_fields, "legacy_role"]
        super().save(*args, **kwargs)

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from apps.core.identifiers import uuid7
from apps.core.models import TimeStampedModel


class TaskStatus(models.TextChoices):
    BACKLOG = "backlog", "Backlog"
    TODO = "todo", "To do"
    IN_PROGRESS = "in_progress", "In progress"
    BLOCKED = "blocked", "Blocked"
    IN_REVIEW = "in_review", "In review"
    DONE = "done", "Done"
    CANCELLED = "cancelled", "Cancelled"


# The single definition of "open" for tasks: everything that is not finished.
# The queryset, the lifecycle, and the dashboard aggregates all derive from
# these, so a second hand-written list cannot quietly disagree with them.
CLOSED_TASK_STATUSES: tuple[str, ...] = (TaskStatus.DONE, TaskStatus.CANCELLED)
OPEN_TASK_STATUSES: tuple[str, ...] = tuple(
    status.value for status in TaskStatus if status.value not in CLOSED_TASK_STATUSES
)


class TaskPriority(models.TextChoices):
    LOW = "low", "Low"
    MEDIUM = "medium", "Medium"
    HIGH = "high", "High"
    URGENT = "urgent", "Urgent"


class TaskQuerySet(models.QuerySet["Task"]):
    def for_organization(self, organization) -> TaskQuerySet:
        return self.filter(organization=organization)

    def open(self) -> TaskQuerySet:
        return self.exclude(status__in=CLOSED_TASK_STATUSES)

    def with_relations(self) -> TaskQuerySet:
        return self.select_related("project", "team", "assignee", "created_by")

    def visible_to(self, user) -> TaskQuerySet:
        """Tasks in organizations where `user` holds an active membership."""
        return self.filter(
            organization__memberships__user=user,
            organization__memberships__is_active=True,
        ).distinct()


class Task(TimeStampedModel):
    """A unit of work inside a project.

    `organization` is denormalized from the project so every isolation filter
    and index can stay on a single column instead of joining through projects.

    ``team`` is the single responsible team (migration plan §6.1). It is
    nullable only to admit rows that pre-date Phase 4: a new task must name a
    team, and a legacy row keeps ``NULL`` until the reconciliation workflow
    assigns one. ``PROTECT`` is the database expression of "a team cannot be
    removed while tasks reference it" (design §5.9).
    """

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="tasks",
    )
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.CASCADE,
        related_name="tasks",
    )
    team = models.ForeignKey(
        "teams.Team",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="tasks",
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    status = models.CharField(
        max_length=16,
        choices=TaskStatus.choices,
        default=TaskStatus.BACKLOG,
        db_index=True,
    )
    priority = models.CharField(
        max_length=16, choices=TaskPriority.choices, default=TaskPriority.MEDIUM
    )
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_tasks",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_tasks",
    )
    due_date = models.DateField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    objects = TaskQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=[s.value for s in TaskStatus]),
                name="task_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(priority__in=[p.value for p in TaskPriority]),
                name="task_priority_valid",
            ),
            models.CheckConstraint(
                condition=~models.Q(title=""),
                name="task_title_not_empty",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "status"], name="task_org_status_idx"),
            models.Index(fields=["project", "status"], name="task_project_status_idx"),
            models.Index(
                fields=["assignee", "status"], name="task_assignee_status_idx"
            ),
            models.Index(fields=["due_date"], name="task_due_date_idx"),
            models.Index(fields=["team", "status"], name="task_team_status_idx"),
        ]

    def __str__(self) -> str:
        return self.title

    @property
    def is_overdue(self) -> bool:
        from django.utils import timezone

        if not self.due_date or self.status in (TaskStatus.DONE, TaskStatus.CANCELLED):
            return False
        return self.due_date < timezone.localdate()

    def clean(self) -> None:
        """Enforce the relationships a task cannot be valid without.

        The tenant pair and the responsible-team connection cross tables, so
        PostgreSQL cannot express them as a CHECK constraint (design §5.11).
        Every write path calls ``full_clean()`` — the services, the HTML forms,
        the admin and DRF — so this is the one place the rule lives.

        A team is required for a new task but optional for an existing one: the
        rows that pre-date Phase 4 keep ``NULL`` until the reconciliation report
        is worked through. Nothing here can *grant* a relationship; every branch
        only refuses an invalid one.
        """
        from apps.organizations.models import Membership
        from apps.projects.models import ProjectTeam
        from apps.teams.models import TeamMembership

        if self.project_id and self.organization_id:
            if self.project.organization_id != self.organization_id:
                raise ValidationError(
                    {"project": "The project must belong to the same organization."}
                )

        if not self.team_id:
            if self._state.adding:
                raise ValidationError(
                    {
                        "team": ValidationError(
                            "A responsible team is required.", code="team_required"
                        )
                    }
                )
        else:
            team = self.team
            if self.organization_id and team.organization_id != self.organization_id:
                raise ValidationError(
                    {"team": "The team must belong to the task's organization."}
                )
            if self.project_id and team.organization_id != self.project.organization_id:
                raise ValidationError(
                    {
                        "team": "The team must belong to the same organization as the project."
                    }
                )
            if (
                self.project_id
                and not ProjectTeam.objects.filter(
                    project_id=self.project_id, team_id=self.team_id
                ).exists()
            ):
                raise ValidationError(
                    {"team": "The team is not connected to the task's project."}
                )

        if self.assignee_id and self.organization_id:
            if (
                not Membership.objects.active()
                .filter(organization_id=self.organization_id, user_id=self.assignee_id)
                .exists()
            ):
                raise ValidationError(
                    {"assignee": "The assignee must be an active organization member."}
                )
            if (
                self.team_id
                and not TeamMembership.objects.active()
                .filter(team_id=self.team_id, user_id=self.assignee_id)
                .exists()
            ):
                raise ValidationError(
                    {
                        "assignee": ValidationError(
                            "The assignee must be an active member of the responsible team.",
                            code="assignee_not_in_team",
                        )
                    }
                )


class TaskTeamBackfillLog(TimeStampedModel):
    """The rows the Phase 4 backfill assigned, so a reverse can be honest.

    ``tasks/0003`` assigns a team only when the project declares exactly one
    connected team. Without an ownership record a reverse would either erase a
    team a human chose afterwards or fail to undo the backfill at all. The table
    is dropped with the compatibility window in Phase 8 (migration plan §6.2).
    """

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    task_id = models.UUIDField(db_index=True)
    team_id = models.UUIDField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["task_id"], name="unique_task_team_backfill_entry"
            )
        ]

    def __str__(self) -> str:
        return f"task {self.task_id} ← team {self.team_id}"

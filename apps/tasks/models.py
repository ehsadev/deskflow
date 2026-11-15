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
    def for_organization(self, organization) -> "TaskQuerySet":
        return self.filter(organization=organization)

    def open(self) -> "TaskQuerySet":
        return self.exclude(status__in=CLOSED_TASK_STATUSES)

    def with_relations(self) -> "TaskQuerySet":
        return self.select_related("project", "assignee", "created_by")

    def visible_to(self, user) -> "TaskQuerySet":
        """Tasks in organizations where `user` holds an active membership."""
        return self.filter(
            organization__memberships__user=user,
            organization__memberships__is_active=True,
        ).distinct()


class Task(TimeStampedModel):
    """A unit of work inside a project.

    `organization` is denormalized from the project so every isolation filter
    and index can stay on a single column instead of joining through projects.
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
        if self.project_id and self.organization_id:
            if self.project.organization_id != self.organization_id:
                raise ValidationError(
                    {"project": "The project must belong to the same organization."}
                )
        if self.assignee_id and self.organization_id:
            from apps.organizations.models import Membership

            if (
                not Membership.objects.active()
                .filter(organization_id=self.organization_id, user_id=self.assignee_id)
                .exists()
            ):
                raise ValidationError(
                    {"assignee": "The assignee must be an active organization member."}
                )

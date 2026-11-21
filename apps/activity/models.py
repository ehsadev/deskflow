"""Activity ledger and comments.

Design notes
------------
* Comments use explicit nullable foreign keys rather than a GenericForeignKey.
  A database CHECK constraint guarantees exactly one target, and referential
  integrity plus indexing stay under the database's control.
* Activity rows are written explicitly by the services that perform the change.
  Signals are deliberately not used: they hide control flow, fire on bulk
  operations unpredictably, and cannot express intent such as "who did it".
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from apps.core.identifiers import uuid7
from apps.core.models import TimeStampedModel


class ActivityVerb(models.TextChoices):
    CREATED = "created", "Created"
    UPDATED = "updated", "Updated"
    STATUS_CHANGED = "status_changed", "Status changed"
    ASSIGNED = "assigned", "Assigned"
    TEAM_ASSIGNED = "team_assigned", "Team assigned"
    COMMENTED = "commented", "Commented"
    MEMBER_ADDED = "member_added", "Member added"
    MEMBER_REMOVED = "member_removed", "Member removed"
    RESOLVED = "resolved", "Resolved"
    CLOSED = "closed", "Closed"
    REOPENED = "reopened", "Reopened"


class Activity(TimeStampedModel):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="activities",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="activities",
    )
    verb = models.CharField(max_length=32, choices=ActivityVerb.choices)
    summary = models.CharField(max_length=255)
    task = models.ForeignKey(
        "tasks.Task",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="activities",
    )
    ticket = models.ForeignKey(
        "tickets.Ticket",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="activities",
    )
    project = models.ForeignKey(
        "projects.Project",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="activities",
    )
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name_plural = "activity"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["organization", "-created_at"], name="activity_org_created_idx"
            ),
            models.Index(
                fields=["task", "-created_at"], name="activity_task_created_idx"
            ),
            models.Index(
                fields=["ticket", "-created_at"], name="activity_ticket_created_idx"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(verb__in=[v.value for v in ActivityVerb]),
                name="activity_verb_valid",
            ),
        ]

    def __str__(self) -> str:
        return self.summary


class Comment(TimeStampedModel):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="comments",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="comments",
    )
    body = models.TextField()
    task = models.ForeignKey(
        "tasks.Task",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="comments",
    )
    ticket = models.ForeignKey(
        "tickets.Ticket",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="comments",
    )

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(
                fields=["task", "created_at"], name="comment_task_created_idx"
            ),
            models.Index(
                fields=["ticket", "created_at"], name="comment_ticket_created_idx"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(task__isnull=False, ticket__isnull=True)
                    | models.Q(task__isnull=True, ticket__isnull=False)
                ),
                name="comment_has_exactly_one_target",
            ),
            models.CheckConstraint(
                condition=~models.Q(body=""),
                name="comment_body_not_empty",
            ),
        ]

    def __str__(self) -> str:
        return f"Comment by {self.author} on {self.task or self.ticket}"

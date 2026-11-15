from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from apps.core.identifiers import uuid7
from apps.core.models import TimeStampedModel


class TicketStatus(models.TextChoices):
    OPEN = "open", "Open"
    IN_PROGRESS = "in_progress", "In progress"
    WAITING_ON_REQUESTER = "waiting_on_requester", "Waiting on requester"
    RESOLVED = "resolved", "Resolved"
    CLOSED = "closed", "Closed"


class TicketPriority(models.TextChoices):
    LOW = "low", "Low"
    MEDIUM = "medium", "Medium"
    HIGH = "high", "High"
    URGENT = "urgent", "Urgent"


class TicketCategory(TimeStampedModel):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="ticket_categories",
    )
    name = models.CharField(max_length=80)
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    description = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "ticket categories"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"],
                name="unique_ticket_category_per_organization",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class TicketQuerySet(models.QuerySet["Ticket"]):
    def for_organization(self, organization) -> "TicketQuerySet":
        return self.filter(organization=organization)

    def open(self) -> "TicketQuerySet":
        return self.exclude(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED])

    def with_relations(self) -> "TicketQuerySet":
        return self.select_related("requester", "assignee", "category")


class Ticket(TimeStampedModel):
    """An internal support request.

    `number` is sequential per organization (never globally), assigned inside a
    transaction that holds a row lock on the organization.
    """

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="tickets",
    )
    number = models.PositiveIntegerField()
    subject = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    category = models.ForeignKey(
        TicketCategory,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tickets",
    )
    status = models.CharField(
        max_length=24,
        choices=TicketStatus.choices,
        default=TicketStatus.OPEN,
        db_index=True,
    )
    priority = models.CharField(
        max_length=16, choices=TicketPriority.choices, default=TicketPriority.MEDIUM
    )
    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="requested_tickets",
    )
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_tickets",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    objects = TicketQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "number"], name="unique_ticket_number_per_org"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=[s.value for s in TicketStatus]),
                name="ticket_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(priority__in=[p.value for p in TicketPriority]),
                name="ticket_priority_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(number__gte=1), name="ticket_number_positive"
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status"], name="ticket_org_status_idx"
            ),
            models.Index(
                fields=["assignee", "status"], name="ticket_assignee_status_idx"
            ),
            models.Index(fields=["requester"], name="ticket_requester_idx"),
        ]

    def __str__(self) -> str:
        return f"#{self.number} {self.subject}"

    @property
    def reference(self) -> str:
        return f"#{self.number}"

    def clean(self) -> None:
        if self.category_id and self.category.organization_id != self.organization_id:
            raise ValidationError(
                {"category": "The category must belong to the same organization."}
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

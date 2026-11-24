"""Dashboard.

Every figure is scoped to the active organization and authorized by the
middleware-resolved membership. Aggregates are computed by the database and
requested in as few statements as possible: the six headline figures are a
handful of conditional `COUNT`s, which PostgreSQL evaluates in two round trips
instead of one per figure. The page therefore stays a fixed number of queries
regardless of data volume.
"""

from __future__ import annotations

from django.db.models import Case, Count, F, IntegerField, Q, Value, When
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from apps.access.integration import visible_activities, visible_tasks
from apps.organizations.permissions import organization_required
from apps.tasks.models import (
    CLOSED_TASK_STATUSES,
    OPEN_TASK_STATUSES,
    Task,
    TaskPriority,
    TaskStatus,
)
from apps.tickets.models import Ticket, TicketStatus

# Task open/closed comes from `apps.tasks.models` so the dashboard cannot hold a
# different opinion from the queryset. Tickets have their own lifecycle and are
# defined here.
CLOSED_TICKET_STATUSES = (TicketStatus.RESOLVED, TicketStatus.CLOSED)
OPEN_TICKET_STATUSES = (
    TicketStatus.OPEN,
    TicketStatus.IN_PROGRESS,
    TicketStatus.WAITING_ON_REQUESTER,
)

# Priority is stored as text, so descending alphabetical order would put
# "urgent" first by accident and "high" last. This ranks the declared order in
# the database instead, keeping the personal task list sorted by what matters.
PRIORITY_RANK = Case(
    When(priority=TaskPriority.URGENT, then=Value(0)),
    When(priority=TaskPriority.HIGH, then=Value(1)),
    When(priority=TaskPriority.MEDIUM, then=Value(2)),
    When(priority=TaskPriority.LOW, then=Value(3)),
    default=Value(4),
    output_field=IntegerField(),
)


@organization_required
def index(request: HttpRequest) -> HttpResponse:
    organization = request.organization
    user = request.user
    today = timezone.localdate()

    # Every task figure is computed from the authorized queryset, before any
    # aggregation: a count never describes a row the viewer may not see.
    tasks = visible_tasks(request)
    # One statement for three task figures, one for three ticket figures. Each
    # `filter=` becomes a `COUNT(...) FILTER (WHERE ...)` inside that statement.
    task_totals = tasks.aggregate(
        mine_open=Count(
            "id", filter=Q(assignee=user) & ~Q(status__in=CLOSED_TASK_STATUSES)
        ),
        mine_overdue=Count(
            "id",
            filter=Q(assignee=user)
            & ~Q(status__in=CLOSED_TASK_STATUSES)
            & Q(due_date__lt=today),
        ),
        org_open=Count("id", filter=Q(status__in=OPEN_TASK_STATUSES)),
    )
    ticket_totals = Ticket.objects.filter(organization=organization).aggregate(
        mine_open=Count(
            "id", filter=Q(assignee=user) & ~Q(status__in=CLOSED_TICKET_STATUSES)
        ),
        mine_requested=Count(
            "id", filter=Q(requester=user) & ~Q(status__in=CLOSED_TICKET_STATUSES)
        ),
        org_open=Count("id", filter=Q(status__in=OPEN_TICKET_STATUSES)),
    )

    my_open_tasks = tasks.filter(assignee=user).exclude(status__in=CLOSED_TASK_STATUSES)
    overdue_tasks = my_open_tasks.filter(due_date__lt=today)
    my_open_tickets = Ticket.objects.filter(
        organization=organization, assignee=user
    ).exclude(status__in=CLOSED_TICKET_STATUSES)

    status_breakdown = (
        tasks.values("status").annotate(total=Count("id")).order_by("status")
    )
    status_labels = dict(TaskStatus.choices)

    recent_activity = (
        visible_activities(request).select_related("actor").order_by("-created_at")[:12]
    )

    context = {
        "open_task_count": task_totals["mine_open"],
        "overdue_task_count": task_totals["mine_overdue"],
        "open_ticket_count": ticket_totals["mine_open"],
        "requested_ticket_count": ticket_totals["mine_requested"],
        "org_open_tasks": task_totals["org_open"],
        "org_open_tickets": ticket_totals["org_open"],
        "overdue_tasks": overdue_tasks.select_related("project").order_by("due_date")[
            :10
        ],
        "my_tasks": my_open_tasks.select_related("project")
        .annotate(priority_rank=PRIORITY_RANK)
        .order_by(
            "priority_rank",
            F("due_date").asc(nulls_last=True),
            "created_at",
            "pk",
        )[:10],
        "my_ticket_list": my_open_tickets.select_related("requester").order_by(
            "-created_at"
        )[:10],
        "status_breakdown": [
            {
                "status": status_labels.get(row["status"], row["status"]),
                "total": row["total"],
            }
            for row in status_breakdown
        ],
        "recent_activity": recent_activity,
    }
    return render(request, "dashboard/index.html", context)

"""Dashboard.

Every figure is scoped to the active organization and authorized by the
middleware-resolved membership. Aggregates use `count()` on indexed filters
rather than loading rows into Python, keeping the page a fixed number of
queries regardless of data volume.
"""

from __future__ import annotations

from django.db.models import Count
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from apps.activity.models import Activity
from apps.organizations.permissions import organization_required
from apps.tasks.models import Task, TaskStatus
from apps.tickets.models import Ticket, TicketStatus


@organization_required
def index(request: HttpRequest) -> HttpResponse:
    organization = request.organization
    today = timezone.localdate()

    my_tasks = Task.objects.filter(organization=organization, assignee=request.user)
    my_open_tasks = my_tasks.exclude(status__in=[TaskStatus.DONE, TaskStatus.CANCELLED])
    overdue_tasks = my_open_tasks.filter(due_date__lt=today)

    my_tickets = Ticket.objects.filter(organization=organization, assignee=request.user)
    my_open_tickets = my_tickets.exclude(
        status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED]
    )

    requested_tickets = Ticket.objects.filter(
        organization=organization, requester=request.user
    ).exclude(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED])

    status_breakdown = (
        Task.objects.filter(organization=organization)
        .values("status")
        .annotate(total=Count("id"))
        .order_by("status")
    )
    status_labels = dict(TaskStatus.choices)

    recent_activity = (
        Activity.objects.filter(organization=organization)
        .select_related("actor")
        .order_by("-created_at")[:12]
    )

    context = {
        "open_task_count": my_open_tasks.count(),
        "overdue_task_count": overdue_tasks.count(),
        "open_ticket_count": my_open_tickets.count(),
        "requested_ticket_count": requested_tickets.count(),
        "org_open_tasks": Task.objects.filter(
            organization=organization,
            status__in=[
                TaskStatus.TODO,
                TaskStatus.IN_PROGRESS,
                TaskStatus.BLOCKED,
                TaskStatus.IN_REVIEW,
            ],
        ).count(),
        "org_open_tickets": Ticket.objects.filter(
            organization=organization,
            status__in=[
                TicketStatus.OPEN,
                TicketStatus.IN_PROGRESS,
                TicketStatus.WAITING_ON_REQUESTER,
            ],
        ).count(),
        "overdue_tasks": overdue_tasks.select_related("project").order_by("due_date")[
            :10
        ],
        "my_tasks": my_open_tasks.select_related("project").order_by(
            "due_date", "-priority"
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

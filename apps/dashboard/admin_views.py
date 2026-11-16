"""Operational administration pages.

These pages live under `/admin/` and are **not** tenant pages: they aggregate
across organizations, which is what platform administration means. Two rules
keep that safe:

* every view requires an active staff account, using Django's own
  `staff_member_required` (so the redirect target is the admin login and the
  permission model is Django's, not a parallel one);
* every view is `require_GET` and read-only. Nothing here can change a record,
  so there is no state-changing request to protect with CSRF. Persistent writes
  stay in the model admin, which already handles permissions and CSRF.

Query discipline matches `apps.dashboard.views`: each table is one grouped
query, each summary card is one `aggregate()` with conditional counts, and the
only per-row loop is over already-fetched objects through `select_related`. Page
cost is therefore constant in the number of rows, which
`tests/test_admin_ops.py` asserts exactly.

Status labels, ordering, and empty rows are computed here rather than in
templates: a template should not be the place that decides that every task
status is shown even when it has no rows.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.contrib import admin
from django.contrib.admin.views.decorators import staff_member_required
from django.core.paginator import Paginator
from django.db.models import Count, Max, Min, Q
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from apps.accounts.models import User
from apps.activity.models import Activity
from apps.notifications.availability import all_availability
from apps.notifications.models import (
    Channel,
    DeliveryStatus,
    Notification,
    NotificationDelivery,
    PushSubscription,
    TelegramLink,
    WhatsAppLink,
)
from apps.organizations.models import Organization
from apps.projects.models import Project, ProjectStatus
from apps.tasks.models import CLOSED_TASK_STATUSES, OPEN_TASK_STATUSES, Task, TaskStatus
from apps.tickets.models import Ticket, TicketStatus

from .admin_forms import (
    DeliveryReportFilterForm,
    TaskReportFilterForm,
    TicketReportFilterForm,
)
from .views import CLOSED_TICKET_STATUSES, OPEN_TICKET_STATUSES

PAGE_SIZE = 25
WORKLOAD_PAGE_SIZE = 20

HELP_PAGES: dict[str, tuple[str, str]] = {
    "index": ("admin/ops/help/index.html", "Administration help"),
    "users-and-organizations": (
        "admin/ops/help/users_organizations.html",
        "Users and organizations",
    ),
    "tasks-and-tickets": ("admin/ops/help/tasks_tickets.html", "Tasks and tickets"),
    "notification-troubleshooting": (
        "admin/ops/help/notification_troubleshooting.html",
        "Notification delivery troubleshooting",
    ),
    "precautions": ("admin/ops/help/precautions.html", "Operational precautions"),
}


@staff_member_required
@require_GET
def channel_health(request: HttpRequest) -> HttpResponse:
    """Safe, read-only view of channel configuration and delivery receipts.

    Only booleans and reasons are rendered for configuration: no setting value,
    credential, phone number or webhook secret reaches this page.
    """
    availability = all_availability()
    connected = {
        Channel.TELEGRAM: TelegramLink.objects.filter(is_verified=True).count(),
        Channel.WHATSAPP: WhatsAppLink.objects.filter(
            is_verified=True, opted_in_at__isnull=False, opted_out_at__isnull=True
        ).count(),
        Channel.WEB_PUSH: PushSubscription.objects.filter(is_active=True).count(),
    }
    counts = {
        (row["channel"], row["status"]): row["total"]
        for row in NotificationDelivery.objects.values("channel", "status").annotate(
            total=Count("id")
        )
    }
    last_success = {
        row["channel"]: row["last"]
        for row in NotificationDelivery.objects.filter(sent_at__isnull=False)
        .values("channel")
        .annotate(last=Max("sent_at"))
    }

    channels = [
        {
            "channel": channel,
            "label": Channel(channel).label,
            "availability": availability[channel],
            "connected": connected.get(channel),
            "pending": counts.get((channel, DeliveryStatus.PENDING), 0),
            "sent": counts.get((channel, DeliveryStatus.SENT), 0),
            "failed": counts.get((channel, DeliveryStatus.FAILED), 0),
            "skipped": counts.get((channel, DeliveryStatus.SKIPPED), 0),
            "last_success": last_success.get(channel),
        }
        for channel in (
            Channel.IN_APP,
            Channel.WEB_PUSH,
            Channel.TELEGRAM,
            Channel.WHATSAPP,
        )
    ]

    recent_failures = (
        NotificationDelivery.objects.filter(status=DeliveryStatus.FAILED)
        .select_related("notification", "notification__recipient")
        .order_by("-updated_at")[:10]
    )
    retry_pending = NotificationDelivery.objects.filter(
        status=DeliveryStatus.PENDING, attempts__gt=0
    ).count()

    return _render(
        request,
        "admin/ops/channels.html",
        title="Channel health",
        availability=availability,
        channels=channels,
        whatsapp_provider=settings.WHATSAPP_PROVIDER,
        retry_pending=retry_pending,
        recent_failures=recent_failures,
    )


def _render(
    request: HttpRequest, template: str, *, title: str, **context: Any
) -> HttpResponse:
    """Render with the chrome Django's admin templates expect.

    `admin.site.each_context()` is deliberately not used: it builds the full app
    list for the sidebar, which costs a permission query per registered app and
    would make page cost depend on the number of installed apps. These pages
    need the site title and header, nothing more.
    """
    site = admin.site
    return render(
        request,
        template,
        {
            "site_title": site.site_title,
            "site_header": site.site_header,
            "site_url": site.site_url,
            "has_permission": True,
            "ops_title": title,
            "title": title,
            **context,
        },
    )


def _status_breakdown(queryset, choices) -> list[dict[str, Any]]:
    """Count `queryset` per status, including statuses with no rows.

    Every declared status appears so the reports read the same way whether a
    status is unused or simply absent from the data.
    """
    counts = dict(queryset.values_list("status").annotate(total=Count("id")))
    return [
        {"value": value, "label": label, "total": counts.get(value, 0)}
        for value, label in choices
    ]


def _page(request: HttpRequest, queryset, *, per_page: int = PAGE_SIZE):
    return Paginator(queryset, per_page).get_page(request.GET.get("page"))


@staff_member_required
@require_GET
def overview(request: HttpRequest) -> HttpResponse:
    today = timezone.localdate()
    now = timezone.now()

    user_totals = User.objects.aggregate(
        total=Count("id"),
        active=Count("id", filter=Q(is_active=True)),
        staff=Count("id", filter=Q(is_staff=True)),
    )
    organization_totals = Organization.objects.aggregate(
        total=Count("id"),
        active=Count("id", filter=Q(is_active=True)),
    )

    # One statement per model, one `COUNT(...) FILTER (WHERE ...)` per figure.
    task_totals = Task.objects.aggregate(
        total=Count("id"),
        open=Count("id", filter=Q(status__in=OPEN_TASK_STATUSES)),
        unassigned_open=Count(
            "id", filter=Q(status__in=OPEN_TASK_STATUSES, assignee__isnull=True)
        ),
        overdue=Count(
            "id", filter=Q(status__in=OPEN_TASK_STATUSES, due_date__lt=today)
        ),
    )
    ticket_totals = Ticket.objects.aggregate(
        total=Count("id"),
        open=Count("id", filter=Q(status__in=OPEN_TICKET_STATUSES)),
        unassigned_open=Count(
            "id", filter=Q(status__in=OPEN_TICKET_STATUSES, assignee__isnull=True)
        ),
    )
    notification_totals = Notification.objects.aggregate(
        total=Count("id"),
        unread=Count("id", filter=Q(is_read=False)),
    )
    delivery_totals = NotificationDelivery.objects.aggregate(
        pending=Count("id", filter=Q(status=DeliveryStatus.PENDING)),
        due=Count(
            "id",
            filter=Q(status=DeliveryStatus.PENDING, next_attempt_at__lte=now),
        ),
        sent=Count("id", filter=Q(status=DeliveryStatus.SENT)),
        failed=Count("id", filter=Q(status=DeliveryStatus.FAILED)),
        skipped=Count("id", filter=Q(status=DeliveryStatus.SKIPPED)),
    )

    recent_activity = Activity.objects.select_related("actor", "organization").order_by(
        "-created_at"
    )[:10]

    return _render(
        request,
        "admin/ops/overview.html",
        title="Operational overview",
        user_totals=user_totals,
        organization_totals=organization_totals,
        task_totals=task_totals,
        ticket_totals=ticket_totals,
        notification_totals=notification_totals,
        delivery_totals=delivery_totals,
        project_breakdown=_status_breakdown(
            Project.objects.all(), ProjectStatus.choices
        ),
        task_breakdown=_status_breakdown(Task.objects.all(), TaskStatus.choices),
        ticket_breakdown=_status_breakdown(Ticket.objects.all(), TicketStatus.choices),
        recent_activity=recent_activity,
    )


@staff_member_required
@require_GET
def task_report(request: HttpRequest) -> HttpResponse:
    """Task status and workload overview.

    The status breakdown is scoped to the selected organization and always shows
    every status; the workload table applies both filters, so "who is carrying
    blocked work?" is one request away.
    """
    today = timezone.localdate()
    form = TaskReportFilterForm(request.GET or None)

    organization = None
    status = ""
    if form.is_valid():
        organization = form.cleaned_data["organization"]
        status = form.cleaned_data["status"]

    organization_scope = Task.objects.all()
    if organization is not None:
        organization_scope = organization_scope.filter(organization=organization)

    workload = organization_scope
    if status:
        workload = workload.filter(status=status)
    workload = (
        workload.values("assignee__email", "assignee_id")
        .annotate(
            total=Count("id"),
            open=Count("id", filter=Q(status__in=OPEN_TASK_STATUSES)),
            overdue=Count(
                "id", filter=Q(status__in=OPEN_TASK_STATUSES, due_date__lt=today)
            ),
        )
        .order_by("-open", "assignee__email")
    )

    return _render(
        request,
        "admin/ops/task_report.html",
        title="Task status and workload",
        form=form,
        organization=organization,
        selected_status=status,
        status_breakdown=_status_breakdown(organization_scope, TaskStatus.choices),
        page_obj=_page(request, workload, per_page=WORKLOAD_PAGE_SIZE),
        is_closed_status=status in CLOSED_TASK_STATUSES,
    )


@staff_member_required
@require_GET
def ticket_report(request: HttpRequest) -> HttpResponse:
    """Ticket status overview and per-organization backlog."""
    form = TicketReportFilterForm(request.GET or None)
    organization = None
    if form.is_valid():
        organization = form.cleaned_data["organization"]

    scope = Ticket.objects.all()
    if organization is not None:
        scope = scope.filter(organization=organization)

    per_organization = (
        scope.exclude(status__in=CLOSED_TICKET_STATUSES)
        .values("organization__name", "organization__slug")
        .annotate(
            open=Count("id"),
            unassigned=Count("id", filter=Q(assignee__isnull=True)),
            oldest=Min("created_at"),
        )
        .order_by("-open", "organization__name")
    )

    return _render(
        request,
        "admin/ops/ticket_report.html",
        title="Ticket status",
        form=form,
        organization=organization,
        status_breakdown=_status_breakdown(scope, TicketStatus.choices),
        page_obj=_page(request, per_organization),
    )


def _delivery_matrix() -> tuple[list[dict[str, Any]], list[str]]:
    """Per-channel delivery counts, pivoted in Python from one grouped query."""
    counts = {
        (row["channel"], row["status"]): row["total"]
        for row in NotificationDelivery.objects.values("channel", "status").annotate(
            total=Count("id")
        )
    }
    statuses = [value for value, _label in DeliveryStatus.choices]
    rows = [
        {
            "label": label,
            "total": sum(counts.get((value, status), 0) for status in statuses),
            "cells": [counts.get((value, status), 0) for status in statuses],
        }
        for value, label in Channel.choices
    ]
    return rows, [label for _value, label in DeliveryStatus.choices]


@staff_member_required
@require_GET
def delivery_report(request: HttpRequest) -> HttpResponse:
    """Notification delivery health: failures first, then the raw rows."""
    form = DeliveryReportFilterForm(request.GET or None)
    channel = ""
    status = ""
    if form.is_valid():
        channel = form.cleaned_data["channel"]
        status = form.cleaned_data["status"]

    deliveries = NotificationDelivery.objects.select_related(
        "notification__recipient"
    ).order_by("-created_at")
    if channel:
        deliveries = deliveries.filter(channel=channel)
    if status:
        deliveries = deliveries.filter(status=status)

    matrix, matrix_columns = _delivery_matrix()

    return _render(
        request,
        "admin/ops/delivery_report.html",
        title="Notification delivery health",
        form=form,
        matrix=matrix,
        matrix_columns=matrix_columns,
        page_obj=_page(request, deliveries),
    )


@staff_member_required
@require_GET
def help_page(request: HttpRequest, page: str) -> HttpResponse:
    """Static internal help. Content lives in templates; there is no logic."""
    try:
        template, title = HELP_PAGES[page]
    except KeyError:
        raise Http404("No such help page.") from None
    return _render(request, template, title=title, help_pages=HELP_PAGES)


__all__ = [
    "delivery_report",
    "help_page",
    "overview",
    "task_report",
    "ticket_report",
]

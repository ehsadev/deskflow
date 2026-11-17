from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.activity.services import add_comment
from apps.accounts.models import User
from apps.organizations.permissions import organization_required

from .forms import TicketFilterForm, TicketForm
from .models import Ticket, TicketStatus
from .services import assign_ticket, change_ticket_status, create_ticket, update_ticket
from .transitions import allowed_targets


@organization_required
def ticket_list(request: HttpRequest) -> HttpResponse:
    tickets = Ticket.objects.for_organization(request.organization).with_relations()

    filter_form = TicketFilterForm(request.GET or None)
    if filter_form.is_valid():
        data = filter_form.cleaned_data
        if data.get("q"):
            tickets = tickets.filter(
                Q(subject__icontains=data["q"]) | Q(description__icontains=data["q"])
            )
        if data.get("status"):
            tickets = tickets.filter(status=data["status"])
        if data.get("priority"):
            tickets = tickets.filter(priority=data["priority"])
        if data.get("scope") == "mine":
            tickets = tickets.filter(assignee=request.user)
        elif data.get("scope") == "requested":
            tickets = tickets.filter(requester=request.user)
        elif data.get("scope") == "unassigned":
            tickets = tickets.filter(assignee__isnull=True)

    paginator = Paginator(tickets, 25)
    page = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "tickets/ticket_list.html",
        {
            "page_obj": page,
            "tickets": page.object_list,
            "filter_form": filter_form,
            "pagination_query": _pagination_query(request),
        },
    )


@organization_required
def ticket_create(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = TicketForm(request.POST, organization=request.organization)
        if form.is_valid():
            try:
                ticket = create_ticket(
                    organization=request.organization,
                    requester=request.user,
                    subject=form.cleaned_data["subject"],
                    description=form.cleaned_data["description"],
                    category=form.cleaned_data["category"],
                    priority=form.cleaned_data["priority"],
                    assignee=form.cleaned_data["assignee"],
                )
            except ValidationError as exc:
                for field, errors in exc.message_dict.items():
                    for error in errors:
                        form.add_error(field if field in form.fields else None, error)
            else:
                messages.success(request, f"Ticket #{ticket.number} created.")
                return redirect("tickets:detail", pk=ticket.pk)
    else:
        form = TicketForm(organization=request.organization)
    return render(request, "tickets/ticket_form.html", {"form": form})


def _pagination_query(request: HttpRequest) -> str:
    """The active filters as a query string, with any page value removed.

    Paging must not silently drop the filters that produced the list. Copying
    the query string and popping ``page`` replaces the page number instead of
    appending a second one, and keeps every other parameter out of the
    application's hands.
    """
    query = request.GET.copy()
    query.pop("page", None)
    return query.urlencode()


def _get_ticket(request: HttpRequest, pk) -> Ticket:
    return get_object_or_404(
        Ticket.objects.for_organization(request.organization).with_relations(), pk=pk
    )


@organization_required
def ticket_detail(request: HttpRequest, pk) -> HttpResponse:
    ticket = _get_ticket(request, pk)
    assignees = User.objects.filter(
        memberships__organization=request.organization,
        memberships__is_active=True,
    ).order_by("email")
    return render(
        request,
        "tickets/ticket_detail.html",
        {
            "ticket": ticket,
            "comments": ticket.comments.select_related("author").order_by("created_at"),
            "activities": ticket.activities.select_related("actor").order_by(
                "-created_at"
            )[:30],
            "allowed_targets": allowed_targets(ticket.status),
            "assignees": assignees,
        },
    )


@organization_required
def ticket_update(request: HttpRequest, pk) -> HttpResponse:
    ticket = _get_ticket(request, pk)
    if request.method == "POST":
        form = TicketForm(
            request.POST, instance=ticket, organization=request.organization
        )
        if form.is_valid():
            try:
                update_ticket(
                    ticket=ticket,
                    actor=request.user,
                    changes=dict(form.cleaned_data),
                )
            except ValidationError as exc:
                for field, errors in exc.message_dict.items():
                    form.add_error(field if field in form.fields else None, errors)
            else:
                messages.success(request, "Ticket updated.")
                return redirect("tickets:detail", pk=ticket.pk)
    else:
        form = TicketForm(instance=ticket, organization=request.organization)
    return render(request, "tickets/ticket_form.html", {"form": form, "ticket": ticket})


@organization_required
@require_POST
def ticket_change_status(request: HttpRequest, pk) -> HttpResponse:
    ticket = _get_ticket(request, pk)
    new_status = request.POST.get("status", "")
    if new_status not in TicketStatus.values:
        messages.error(request, "Unknown status.")
        return redirect("tickets:detail", pk=ticket.pk)
    try:
        change_ticket_status(ticket=ticket, new_status=new_status, actor=request.user)
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    else:
        messages.success(request, f"Ticket moved to {TicketStatus(new_status).label}.")
    return redirect("tickets:detail", pk=ticket.pk)


@organization_required
@require_POST
def ticket_assign(request: HttpRequest, pk) -> HttpResponse:
    ticket = _get_ticket(request, pk)
    assignee_id = request.POST.get("assignee") or None
    assignee = None
    if assignee_id:
        assignee = get_object_or_404(
            User.objects.filter(
                memberships__organization=request.organization,
                memberships__is_active=True,
            ),
            pk=assignee_id,
        )
    try:
        assign_ticket(ticket=ticket, assignee=assignee, actor=request.user)
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    else:
        messages.success(request, "Assignment updated.")
    return redirect("tickets:detail", pk=ticket.pk)


@organization_required
@require_POST
def ticket_comment(request: HttpRequest, pk) -> HttpResponse:
    ticket = _get_ticket(request, pk)
    try:
        add_comment(
            author=request.user,
            organization=request.organization,
            body=request.POST.get("body", ""),
            ticket=ticket,
        )
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    return redirect("tickets:detail", pk=ticket.pk)

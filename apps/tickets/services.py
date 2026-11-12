"""Ticket use-cases.

Concurrency: ticket numbers are per organization, so creation locks the
organization row before reading the current maximum. Without that lock two
simultaneous requests would read the same maximum and collide on the unique
constraint.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.accounts.models import User
from apps.activity.models import ActivityVerb
from apps.activity.services import record_activity
from apps.notifications import events as notification_events
from apps.organizations.models import Organization

from .models import Ticket, TicketStatus
from .transitions import can_transition


@transaction.atomic
def create_ticket(
    *,
    organization: Organization,
    requester: User,
    subject: str,
    description: str = "",
    category=None,
    priority: str = "medium",
    assignee: User | None = None,
) -> Ticket:
    locked_org = Organization.objects.select_for_update().get(pk=organization.pk)
    current_max = (
        Ticket.objects.filter(organization=locked_org).aggregate(Max("number"))[
            "number__max"
        ]
        or 0
    )
    ticket = Ticket(
        organization=locked_org,
        number=current_max + 1,
        subject=subject.strip(),
        description=description,
        category=category,
        priority=priority,
        requester=requester,
        assignee=assignee,
    )
    ticket.full_clean()
    ticket.save()
    record_activity(
        organization=locked_org,
        actor=requester,
        verb=ActivityVerb.CREATED,
        summary=f"{requester.display_name} opened ticket #{ticket.number}: {ticket.subject}",
        ticket=ticket,
        metadata={"number": ticket.number},
    )
    notification_events.ticket_created(ticket=ticket)
    return ticket


@transaction.atomic
def change_ticket_status(*, ticket: Ticket, new_status: str, actor: User) -> Ticket:
    locked = Ticket.objects.select_for_update().get(pk=ticket.pk)
    previous = locked.status

    if not can_transition(previous, new_status):
        raise ValidationError(
            f"Cannot move a ticket from “{locked.get_status_display()}” to "
            f"“{TicketStatus(new_status).label}”."
        )
    if previous == new_status:
        return locked

    locked.status = new_status
    now = timezone.now()
    if new_status == TicketStatus.RESOLVED:
        locked.resolved_at = now
    elif new_status == TicketStatus.CLOSED:
        locked.closed_at = now
        if locked.resolved_at is None:
            locked.resolved_at = now
    elif new_status == TicketStatus.OPEN:
        locked.resolved_at = None
        locked.closed_at = None

    locked.full_clean()
    locked.save(update_fields=["status", "resolved_at", "closed_at", "updated_at"])

    verb = {
        TicketStatus.RESOLVED: ActivityVerb.RESOLVED,
        TicketStatus.CLOSED: ActivityVerb.CLOSED,
        TicketStatus.OPEN: ActivityVerb.REOPENED,
    }.get(new_status, ActivityVerb.STATUS_CHANGED)

    record_activity(
        organization=locked.organization,
        actor=actor,
        verb=verb,
        summary=(
            f"{actor.display_name} moved ticket #{locked.number} from "
            f"{TicketStatus(previous).label} to {TicketStatus(new_status).label}"
        ),
        ticket=locked,
        metadata={"from": previous, "to": new_status},
    )
    notification_events.ticket_status_changed(
        ticket=locked, actor=actor, previous_status=previous
    )
    return locked

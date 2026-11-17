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
from apps.organizations.models import Membership, Organization

from .models import Ticket, TicketStatus
from .transitions import can_transition

# Assignee and status have dedicated events, so editing them is not an
# ``UPDATED`` entry.
TICKET_UPDATED_FIELDS: tuple[str, ...] = (
    "subject",
    "description",
    "category",
    "priority",
)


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
def assign_ticket(*, ticket: Ticket, assignee: User | None, actor: User) -> Ticket:
    """Set or clear the assignee, recording the change and notifying them.

    Only an active member of the ticket's organization can be assigned. The
    comparison happens under a row lock and against the stored value, so a
    repeated submission is a no-op rather than a second ledger entry.
    """
    locked = Ticket.objects.select_for_update().get(pk=ticket.pk)
    new_assignee_id = assignee.pk if assignee is not None else None

    if new_assignee_id is not None and not (
        Membership.objects.active()
        .filter(organization=locked.organization, user_id=new_assignee_id)
        .exists()
    ):
        raise ValidationError(
            "The assignee must be an active member of the organization."
        )

    if locked.assignee_id == new_assignee_id:
        return locked

    locked.assignee = assignee
    locked.full_clean()
    locked.save(update_fields=["assignee", "updated_at"])

    target = assignee.display_name if assignee is not None else "nobody"
    record_activity(
        organization=locked.organization,
        actor=actor,
        verb=ActivityVerb.ASSIGNED,
        summary=f"{actor.display_name} assigned ticket #{locked.number} to {target}",
        ticket=locked,
        metadata={"assignee_id": str(assignee.pk) if assignee is not None else None},
    )
    if assignee is not None:
        # `notify()` already suppresses self-notification, so no extra check.
        notification_events.ticket_assigned(ticket=locked, actor=actor)
    return locked


@transaction.atomic
def update_ticket(*, ticket: Ticket, actor: User, changes: dict) -> Ticket:
    """Apply an edit through one path, recording material changes once."""
    locked = Ticket.objects.select_for_update().get(pk=ticket.pk)
    changed: list[str] = []

    for field in TICKET_UPDATED_FIELDS:
        if field not in changes:
            continue
        value = changes[field]
        if field == "subject" and isinstance(value, str):
            value = value.strip()
        current = getattr(locked, field)
        if field == "category":
            current_id = getattr(locked, "category_id")
            if current_id == (value.pk if value is not None else None):
                continue
        elif current == value:
            continue
        setattr(locked, field, value)
        changed.append(field)

    if changed:
        locked.full_clean()
        locked.save(update_fields=[*changed, "updated_at"])
        record_activity(
            organization=locked.organization,
            actor=actor,
            verb=ActivityVerb.UPDATED,
            summary=f"{actor.display_name} updated ticket #{locked.number}",
            ticket=locked,
            metadata={"fields": changed},
        )

    if "assignee" in changes:
        locked = assign_ticket(ticket=locked, assignee=changes["assignee"], actor=actor)

    return locked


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

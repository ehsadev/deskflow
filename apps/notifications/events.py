"""Domain-event translation.

Domain services call these helpers; they decide who should hear about a change
and what the message says. Providers are never referenced here, so adding a
channel cannot require touching task or ticket code.
"""

from __future__ import annotations

from django.urls import reverse

from apps.accounts.models import User

from .models import EventType
from .services import notify


def _task_url(task) -> str:
    return reverse("tasks:detail", kwargs={"pk": task.pk})


def _ticket_url(ticket) -> str:
    return reverse("tickets:detail", kwargs={"pk": ticket.pk})


def task_assigned(*, task, actor: User) -> None:
    if task.assignee_id is None:
        return
    notify(
        recipient=task.assignee,
        actor=actor,
        organization=task.organization,
        event_type=EventType.TASK_ASSIGNED,
        title=f"You were assigned “{task.title}”",
        body=f"Project: {task.project.name} · Priority: {task.get_priority_display()}",
        url=_task_url(task),
        task=task,
    )


def task_status_changed(*, task, actor: User, previous_status: str) -> None:
    targets = {task.assignee_id, task.created_by_id} - {None, actor.pk}
    for user_id in targets:
        recipient = User.objects.filter(pk=user_id).first()
        if recipient is None:
            continue
        notify(
            recipient=recipient,
            actor=actor,
            organization=task.organization,
            event_type=EventType.TASK_STATUS_CHANGED,
            title=f"“{task.title}” is now {task.get_status_display()}",
            body=f"Moved from {previous_status} by {actor.display_name}.",
            url=_task_url(task),
            task=task,
        )


def ticket_assigned(*, ticket, actor: User) -> None:
    if ticket.assignee_id is None:
        return
    notify(
        recipient=ticket.assignee,
        actor=actor,
        organization=ticket.organization,
        event_type=EventType.TICKET_ASSIGNED,
        title=f"You were assigned ticket {ticket.reference}",
        body=ticket.subject,
        url=_ticket_url(ticket),
        ticket=ticket,
    )


def ticket_created(*, ticket) -> None:
    """Tell the assignee (if any) that a new ticket arrived."""
    if ticket.assignee_id is None or ticket.assignee_id == ticket.requester_id:
        return
    notify(
        recipient=ticket.assignee,
        actor=ticket.requester,
        organization=ticket.organization,
        event_type=EventType.TICKET_CREATED,
        title=f"New ticket {ticket.reference}: {ticket.subject}",
        body=f"Priority: {ticket.get_priority_display()}",
        url=_ticket_url(ticket),
        ticket=ticket,
    )


def ticket_status_changed(*, ticket, actor: User, previous_status: str) -> None:
    recipients = {ticket.requester_id, ticket.assignee_id} - {None, actor.pk}
    for user_id in recipients:
        recipient = User.objects.filter(pk=user_id).first()
        if recipient is None:
            continue
        notify(
            recipient=recipient,
            actor=actor,
            organization=ticket.organization,
            event_type=EventType.TICKET_STATUS_CHANGED,
            title=f"Ticket {ticket.reference} is now {ticket.get_status_display()}",
            body=ticket.subject,
            url=_ticket_url(ticket),
            ticket=ticket,
        )


def comment_added(*, comment, actor: User) -> None:
    """Notify the people invested in the target, never the author."""
    task = comment.task
    ticket = comment.ticket

    if task is not None:
        recipients = {task.assignee_id, task.created_by_id} - {None, actor.pk}
        for user_id in recipients:
            recipient = User.objects.filter(pk=user_id).first()
            if recipient is None:
                continue
            notify(
                recipient=recipient,
                actor=actor,
                organization=task.organization,
                event_type=EventType.TASK_COMMENTED,
                title=f"New comment on “{task.title}”",
                body=comment.body[:200],
                url=_task_url(task),
                task=task,
            )
    elif ticket is not None:
        recipients = {ticket.requester_id, ticket.assignee_id} - {None, actor.pk}
        for user_id in recipients:
            recipient = User.objects.filter(pk=user_id).first()
            if recipient is None:
                continue
            notify(
                recipient=recipient,
                actor=actor,
                organization=ticket.organization,
                event_type=EventType.TICKET_COMMENTED,
                title=f"New comment on ticket {ticket.reference}",
                body=comment.body[:200],
                url=_ticket_url(ticket),
                ticket=ticket,
            )

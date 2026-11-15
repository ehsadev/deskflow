"""Explicit activity recording and comment creation.

Every domain service calls these helpers when it changes state, which keeps the
audit trail adjacent to the operation instead of relying on signals.
"""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.accounts.models import User
from apps.notifications import events as notification_events

from .models import Activity, ActivityVerb, Comment


def record_activity(
    *,
    organization,
    actor: User | None,
    verb: str,
    summary: str,
    task=None,
    ticket=None,
    project=None,
    metadata: dict[str, Any] | None = None,
) -> Activity:
    """Append an immutable activity entry."""
    return Activity.objects.create(
        organization=organization,
        actor=actor,
        verb=verb,
        summary=summary[:255],
        task=task,
        ticket=ticket,
        project=project,
        metadata=metadata or {},
    )


@transaction.atomic
def add_comment(
    *,
    author: User,
    organization,
    body: str,
    task=None,
    ticket=None,
) -> Comment:
    """Create a comment on exactly one target and log the activity."""
    body = (body or "").strip()
    if not body:
        raise ValidationError("A comment cannot be empty.")
    if (task is None) == (ticket is None):
        raise ValidationError(
            "A comment must target exactly one of a task or a ticket."
        )
    target = task if task is not None else ticket
    if target.organization_id != organization.pk:
        raise ValidationError("The comment target belongs to another organization.")

    comment = Comment.objects.create(
        organization=organization, author=author, body=body, task=task, ticket=ticket
    )
    target_label = (
        f"task “{task.title}”" if task is not None else f"ticket #{ticket.number}"
    )
    record_activity(
        organization=organization,
        actor=author,
        verb=ActivityVerb.COMMENTED,
        summary=f"{author.display_name} commented on {target_label}",
        task=task,
        ticket=ticket,
        metadata={"comment_id": str(comment.pk)},
    )
    notification_events.comment_added(comment=comment, actor=author)
    return comment

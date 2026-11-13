"""Task lifecycle definition.

The transition table is data, not scattered `if` statements, so it can be
tested exhaustively and reused by forms and the API.
"""

from __future__ import annotations

from .models import CLOSED_TASK_STATUSES, TaskStatus

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    TaskStatus.BACKLOG: {TaskStatus.TODO, TaskStatus.CANCELLED},
    TaskStatus.TODO: {
        TaskStatus.IN_PROGRESS,
        TaskStatus.BLOCKED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.IN_PROGRESS: {
        TaskStatus.IN_REVIEW,
        TaskStatus.BLOCKED,
        TaskStatus.DONE,
        TaskStatus.CANCELLED,
    },
    TaskStatus.BLOCKED: {
        TaskStatus.TODO,
        TaskStatus.IN_PROGRESS,
        TaskStatus.CANCELLED,
    },
    TaskStatus.IN_REVIEW: {TaskStatus.IN_PROGRESS, TaskStatus.DONE},
    TaskStatus.DONE: {TaskStatus.IN_PROGRESS},
    TaskStatus.CANCELLED: {TaskStatus.TODO},
}

# Terminal and closed are the same set: a task that cannot be open is finished.
# Shared rather than restated so the lifecycle and the aggregates cannot drift.
TERMINAL_STATUSES: frozenset[str] = frozenset(CLOSED_TASK_STATUSES)


def can_transition(current: str, target: str) -> bool:
    """Return True when moving from `current` to `target` is permitted."""
    if current == target:
        return True
    return target in ALLOWED_TRANSITIONS.get(current, set())


def allowed_targets(current: str) -> list[str]:
    return sorted(ALLOWED_TRANSITIONS.get(current, set()))

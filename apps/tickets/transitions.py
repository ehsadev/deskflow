from __future__ import annotations

from .models import TicketStatus

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    TicketStatus.OPEN: {
        TicketStatus.IN_PROGRESS,
        TicketStatus.WAITING_ON_REQUESTER,
        TicketStatus.RESOLVED,
        TicketStatus.CLOSED,
    },
    TicketStatus.IN_PROGRESS: {
        TicketStatus.WAITING_ON_REQUESTER,
        TicketStatus.RESOLVED,
        TicketStatus.CLOSED,
    },
    TicketStatus.WAITING_ON_REQUESTER: {
        TicketStatus.IN_PROGRESS,
        TicketStatus.RESOLVED,
    },
    TicketStatus.RESOLVED: {TicketStatus.CLOSED, TicketStatus.OPEN},
    TicketStatus.CLOSED: {TicketStatus.OPEN},
}

TERMINAL_STATUSES: frozenset[str] = frozenset({TicketStatus.CLOSED})


def can_transition(current: str, target: str) -> bool:
    if current == target:
        return True
    return target in ALLOWED_TRANSITIONS.get(current, set())


def allowed_targets(current: str) -> list[tuple[str, str]]:
    labels = dict(TicketStatus.choices)
    return [(value, labels[value]) for value in ALLOWED_TRANSITIONS.get(current, set())]

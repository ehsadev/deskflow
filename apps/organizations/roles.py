"""Organization role vocabulary.

Roles are ranked so authorization checks read as "at least this role" instead
of enumerating every acceptable role at each call site.
"""

from __future__ import annotations

from django.db import models


class Role(models.TextChoices):
    OWNER = "owner", "Owner"
    ADMIN = "admin", "Administrator"
    MEMBER = "member", "Member"


ROLE_RANK: dict[str, int] = {
    Role.MEMBER: 10,
    Role.ADMIN: 20,
    Role.OWNER: 30,
}


def role_at_least(role: str, minimum: str) -> bool:
    """Return True when `role` is equal to or stronger than `minimum`."""
    return ROLE_RANK.get(role, 0) >= ROLE_RANK[minimum]


def roles_at_least(minimum: str) -> list[str]:
    """All role values satisfying `minimum`, for queryset filtering."""
    return [role for role, rank in ROLE_RANK.items() if rank >= ROLE_RANK[minimum]]

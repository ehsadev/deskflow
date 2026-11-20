"""The Phase 3 legacy-role compatibility projection (migration plan §5.4).

`Membership.legacy_role`, `ProjectMembership.legacy_role` and
`TeamMembership.legacy_role` are **compatibility columns**, not role identities.
They exist for two reasons only:

* a process still running the pre-Phase-3 code keeps a correct answer during a
  rolling restart (``ACCESS_ROLE_DUAL_WRITE``); and
* the Phase 3 reverse migrations can restore the pre-Phase-3 strings.

A role key is therefore *never* written into those columns. Keys are up to 64
characters, may be chosen by a tenant, and need not be one of the legacy values;
copying a key into a 16-character column either truncates it, fails the write, or
— worst — makes an old reader treat an arbitrary custom key as a privileged
legacy role.

The column holds exactly one of the documented legacy values, or ``NULL``.
``NULL`` means "this role has no legacy representation", and every legacy reader
must treat it as no role at all. That is the fail-closed direction:

* a seeded preset with a documented legacy counterpart keeps it exactly (the
  migration plan §5.1 mapping), so an old process sees the same value it wrote;
* a custom role, a role of another scope, a template, and the seeded ``observer``
  preset (which has no legacy counterpart) project to ``NULL``;
* an old rank check (``ROLE_RANK.get(value, 0)``) and an old equality check
  (``value == "lead"``) both deny ``NULL``, so no unrepresentable role can be
  mistaken for one that carries authority.

The projection is deliberately one-way. ``is_system`` and ``key`` narrow it — a
row must be the seeded preset of the right scope — and never widen it, so
identity can only *remove* a legacy representation, never grant one. Nothing
here reads ``RolePermission``: the compatibility value is a down-level label for
old readers, never an authorization input for the current code.
"""

from __future__ import annotations

from typing import Any, Final

#: Seeded organization role key → legacy organization string (plan §5.1).
ORGANIZATION_LEGACY_ROLE_BY_KEY: Final[dict[str, str]] = {
    "owner": "owner",
    "admin": "admin",
    "member": "member",
}

#: Seeded project role key → legacy project string (plan §5.1). The seeded keys
#: differ from the legacy values, so a custom role keyed ``lead`` is not a lead.
PROJECT_LEGACY_ROLE_BY_KEY: Final[dict[str, str]] = {
    "project_lead": "lead",
    "project_contributor": "member",
}

#: Seeded team role key → legacy team string (plan §5.1).
TEAM_LEGACY_ROLE_BY_KEY: Final[dict[str, str]] = {
    "team_manager": "manager",
    "team_member": "member",
}

LEGACY_ROLE_BY_SCOPE: Final[dict[str, dict[str, str]]] = {
    "organization": ORGANIZATION_LEGACY_ROLE_BY_KEY,
    "project": PROJECT_LEGACY_ROLE_BY_KEY,
    "team": TEAM_LEGACY_ROLE_BY_KEY,
}

#: Every value a compatibility column may hold, per scope. ``NULL`` is the
#: additional, and only other, allowed value.
LEGACY_ROLE_VALUES: Final[dict[str, frozenset[str]]] = {
    scope: frozenset(mapping.values())
    for scope, mapping in LEGACY_ROLE_BY_SCOPE.items()
}


def legacy_role_value(role: Any, *, scope_type: str) -> str | None:
    """The documented legacy value for ``role``, or ``None``.

    ``None`` is an answer, not a failure: it means the role cannot be expressed
    in the pre-Phase-3 vocabulary, so the compatibility column stays ``NULL``
    and every legacy reader fails closed. Callers write the result verbatim and
    never fall back to ``role.key``.
    """
    if role is None:
        return None
    # A global template is a definition, never a grant.
    if getattr(role, "organization_id", None) is None:
        return None
    # Only the seeded preset has a documented counterpart. A custom role is
    # unknown to the legacy vocabulary even when its key happens to match one.
    if not getattr(role, "is_system", False):
        return None
    if getattr(role, "scope_type", None) != scope_type:
        return None
    return LEGACY_ROLE_BY_SCOPE[scope_type].get(role.key)


def is_legacy_representable(value: str | None, *, scope_type: str) -> bool:
    """Whether ``value`` is a legal compatibility value for ``scope_type``."""
    return value is None or value in LEGACY_ROLE_VALUES[scope_type]

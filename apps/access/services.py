"""Access-control services.

Phase 1 ships the provisioning wrapper plus the two role-assignability
predicates of design §5.2, so "which roles may be granted here" is written once
and shared by every later write and read path:

``resolve_assignable_role(role, *, organization, scope_type)``
    Write-time form. Resolves a ``Role`` or a role id, locks the row inside the
    caller's transaction, and raises ``ValidationError`` carrying a fixed reason
    code when the role may not be assigned here.

``usable_role(role, *, organization, scope_type)``
    Read-time form. The same rule as a boolean: it never raises, so a role that
    fails simply grants nothing.

The authorization resolver, ``require_grantable`` and the grant helpers belong
to later phases and are deliberately absent.
"""

from __future__ import annotations

from typing import Any, Final

from django.core.exceptions import ValidationError
from django.db import connections

from .models import REACH, Role, RolePermission
from .provisioning import provision_organization_roles as _provision

# Fixed reason codes (design §5.2). The five checks run in this order and the
# first failure wins, so a caller can never learn a weaker reason for a stronger
# failure — and no branch treats a template as "everyone's".
ROLE_MISSING: Final = "role_missing"
TEMPLATE_NOT_ASSIGNABLE: Final = "template_not_assignable"
WRONG_ORGANIZATION: Final = "wrong_organization"
WRONG_SCOPE: Final = "wrong_scope"
INACTIVE_ROLE: Final = "inactive_role"

#: The scope types a caller may pass. Supplied by the caller, never inferred
#: from the role, so an organization role can never satisfy a project check.
SCOPE_TYPES: Final = frozenset(REACH)

_MESSAGES: Final[dict[str, str]] = {
    ROLE_MISSING: "A role must be supplied and must exist.",
    TEMPLATE_NOT_ASSIGNABLE: (
        "A System Role template is a definition and is never assignable."
    ),
    WRONG_ORGANIZATION: "The role belongs to a different organization.",
    WRONG_SCOPE: "The role's scope does not match the assignment scope.",
    INACTIVE_ROLE: "A deactivated role may not be assigned.",
}


def _load_role(role: Any, *, lock: bool) -> Role | None:
    """Resolve ``role`` (a ``Role`` or an id) to a current row, or ``None``.

    The row is re-read by primary key, so a stale instance can never pass a
    check its database row would fail. ``SELECT ... FOR UPDATE`` needs a
    transaction to hold the lock, so the row is locked when the caller is inside
    one and read plainly otherwise; a caller outside a transaction owns no lock
    to begin with.
    """
    if role is None:
        return None
    if isinstance(role, Role):
        primary_key = role.pk
    else:
        primary_key = role
        if isinstance(primary_key, str) and not primary_key.strip():
            return None
    if primary_key is None:
        return None

    queryset = Role.objects.all()
    if lock and connections[queryset.db].in_atomic_block:
        queryset = queryset.select_for_update()
    try:
        return queryset.filter(pk=primary_key).first()
    except (TypeError, ValueError, ValidationError):
        # A blank, malformed, or non-UUID id is "no such role", not an error
        # the caller has to interpret: fail closed with ``role_missing``.
        return None


def _assignability_failure(
    role: Role | None,
    *,
    organization: Any,
    scope_type: str,
) -> str | None:
    """Return the first failing reason code for ``role``, or ``None``."""
    if role is None:
        return ROLE_MISSING
    # Checked before any tenant comparison, so no path can conclude that a
    # template belongs to "every" organization.
    if role.organization_id is None:
        return TEMPLATE_NOT_ASSIGNABLE
    if (
        organization is None
        or organization.pk is None
        or role.organization_id != organization.pk
    ):
        return WRONG_ORGANIZATION
    if role.scope_type != scope_type or scope_type not in SCOPE_TYPES:
        return WRONG_SCOPE
    if not role.is_active:
        return INACTIVE_ROLE
    return None


def resolve_assignable_role(
    role: Any,
    *,
    organization: Any,
    scope_type: str,
) -> Role:
    """Return ``role`` if it may be assigned in ``organization``, else raise.

    Accepts a ``Role`` or a role id. ``is_system`` is provenance, not authority:
    a seeded organization instance is assignable inside its tenant, while a
    global template, another tenant's role, a role of the wrong scope and a
    deactivated role are all rejected.
    """
    resolved = _load_role(role, lock=True)
    failure = _assignability_failure(
        resolved, organization=organization, scope_type=scope_type
    )
    if failure is not None:
        raise ValidationError(_MESSAGES[failure], code=failure)
    return resolved  # type: ignore[return-value]


def usable_role(role: Any, *, organization: Any, scope_type: str) -> bool:
    """Return whether ``role`` may be assigned in ``organization``.

    The read-time form of :func:`resolve_assignable_role`: same rule, no
    exception, no lock. A role that fails yields no grant rather than a partial
    one.
    """
    resolved = _load_role(role, lock=False)
    return (
        _assignability_failure(
            resolved, organization=organization, scope_type=scope_type
        )
        is None
    )


def provision_organization_roles(*, organization) -> list[Role]:
    """Create this organization's Role instances inside the caller's transaction.

    The caller owns the transaction: organization creation and provisioning
    commit or roll back together.
    """
    return _provision(
        organization=organization,
        role_model=Role,
        role_permission_model=RolePermission,
    )

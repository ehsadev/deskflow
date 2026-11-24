"""Access-control services.

Phase 1 ships the provisioning wrapper plus the two role-assignability
predicates of design §5.2, so "which roles may be granted here" is written once
and shared by every later write and read path:

``resolve_assignable_role(role, *, organization, scope_type)``
    Write-time form. Requires a caller-owned transaction, resolves a ``Role`` or
    a role id, locks the row with ``SELECT … FOR UPDATE``, and raises
    ``ValidationError`` carrying a fixed reason code when the role may not be
    assigned here. A caller outside a transaction is refused with
    :class:`RoleAssignmentTransactionRequired` instead of receiving an unlocked
    read: the lock is the guarantee, so a call that cannot hold it is a bug.

``usable_role(role, *, organization, scope_type)``
    Read-time form. The same rule as a boolean: it never raises, so a role that
    fails simply grants nothing.

Phase 3 adds the two predicates the membership services need and nothing more:

``organization_permission_codes(*, user, organization)``
    The permission codes an actor currently holds at organization scope, read
    from their active internal membership and its organization role. Fail-closed:
    no membership, an inactive or external membership, no role, or a deactivated
    role all yield the empty set.

``require_permission(actor, code, *, organization)``
    ``organization.manage_members`` and its siblings. Raises ``PermissionDenied``.

``require_grantable(actor, role, *, organization)``
    Design §7.4 rule 3: every permission in the role must already be in the
    actor's organization permission set. Never inspects the role's ``key``,
    ``name``, ``is_system`` or a rank.

The authorization resolver and the read-time ``can()`` predicate now live in
``apps.organizations.permissions`` (Phase 6, step 1). The query policies and the
call-site conversion remain absent.
"""

from __future__ import annotations

from typing import Any, Final

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections, router

from .catalog import EXTERNAL_PERMISSION_ALLOWLIST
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


class RoleAssignmentTransactionRequired(RuntimeError):
    """Raised when ``resolve_assignable_role`` is called outside a transaction.

    The write-time predicate locks the role row so a concurrent tenant edit —
    deactivation, a permission change, a scope change — cannot land between the
    check and the assignment the caller writes next. Only the caller's
    transaction can hold that lock until its commit. Opening an implicit
    transaction here would commit before the caller wrote anything, leaving the
    lock decorative, so the contract is refused rather than degraded. This is a
    caller defect, never a request outcome: it is not caught to skip the lock.
    """


_TRANSACTION_REQUIRED = (
    "resolve_assignable_role requires a caller-owned transaction: the role row "
    "is locked with SELECT ... FOR UPDATE and the caller must write the "
    "assignment before that transaction commits."
)


def _load_role(role: Any, *, lock: bool) -> Role | None:
    """Resolve ``role`` (a ``Role`` or an id) to a current row, or ``None``.

    The row is re-read by primary key, so a stale instance can never pass a
    check its database row would fail. ``lock=True`` is the write-time form: it
    takes ``SELECT … FOR UPDATE`` on the alias that would carry the assignment
    write and refuses to run outside a transaction, because a lock released
    immediately protects nothing. The guard runs first, before the argument is
    resolved, so a misplaced call is never reported as a validation failure.
    """
    if lock:
        alias = router.db_for_write(Role)
        if not connections[alias].in_atomic_block:
            raise RoleAssignmentTransactionRequired(_TRANSACTION_REQUIRED)
        queryset = Role.objects.using(alias).select_for_update()
    else:
        queryset = Role.objects.all()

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

    Must be called inside the transaction that writes the assignment, so the row
    lock lasts until that write commits; outside one it raises
    :class:`RoleAssignmentTransactionRequired`.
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


#: Fixed refusal code for a grant the actor's own permission set cannot cover.
GRANT_NOT_PERMITTED: Final = "grant_not_permitted"


def role_instance_for_key(*, organization: Any, key: str | None) -> Role | None:
    """Resolve an organization-owned role instance by its key, or ``None``.

    Tenant-scoped and template-free by construction: the filter names a concrete
    organization, so a global System Role template can never be returned. The
    caller still passes the result through :func:`resolve_assignable_role`, which
    repeats every check and locks the row.
    """
    if organization is None or organization.pk is None or not key:
        return None
    return Role.objects.filter(organization_id=organization.pk, key=key).first()


def permission_codes_for_role(role: Role | None) -> frozenset[str]:
    """The permission codes a role grants, or the empty set."""
    if role is None or role.pk is None:
        return frozenset()
    return frozenset(
        RolePermission.objects.filter(role_id=role.pk).values_list(
            "permission_id", flat=True
        )
    )


def organization_permission_codes(*, user: Any, organization: Any) -> frozenset[str]:
    """Codes ``user`` holds at organization scope, fail-closed.

    Reads the active internal membership and its organization role. An inactive
    organization, an inactive or external membership, a membership with no role
    (the shape a conversion leaves behind) and a deactivated role all grant
    nothing. No role rank or key is consulted.
    """
    from apps.organizations.models import Membership

    if user is None or not getattr(user, "is_authenticated", False):
        return frozenset()
    if organization is None or organization.pk is None:
        return frozenset()
    if not getattr(organization, "is_active", True):
        return frozenset()
    membership = (
        Membership.objects.filter(
            user=user,
            organization_id=organization.pk,
            is_active=True,
            membership_type="internal",
        )
        .select_related("organization_role")
        .first()
    )
    if membership is None:
        return frozenset()
    role = membership.organization_role
    if role is None or not role.is_active:
        return frozenset()
    if role.organization_id != organization.pk or role.scope_type != "organization":
        return frozenset()
    return permission_codes_for_role(role)


def _active_internal_membership(*, user: Any, organization: Any):
    """The actor's active internal membership in ``organization``, or ``None``."""
    from apps.organizations.models import Membership

    if user is None or not getattr(user, "is_authenticated", False):
        return None
    if organization is None or organization.pk is None:
        return None
    return Membership.objects.filter(
        user=user,
        organization_id=organization.pk,
        is_active=True,
        membership_type="internal",
    ).first()


def require_permission(actor: Any, code: str, *, organization: Any):
    """Require ``code`` in ``organization``; raise ``PermissionDenied`` otherwise.

    Returns the actor's membership for chaining. An external member can never
    pass, because an external membership holds no organization role at all.
    """
    membership = _active_internal_membership(user=actor, organization=organization)
    if membership is None:
        raise PermissionDenied("You are not an active member of this organization.")
    if not getattr(organization, "is_active", True):
        raise PermissionDenied("This organization is inactive.")
    if code not in organization_permission_codes(user=actor, organization=organization):
        raise PermissionDenied("Your role does not allow this action.")
    return membership


def require_grantable(actor: Any, role: Any, *, organization: Any) -> Role:
    """Return ``role`` if ``actor`` may hand it out, else raise.

    The role first passes :func:`resolve_assignable_role` (resolves, not a
    template, same tenant, organization scope, active) and then design §7.4
    rule 3: every permission in it must already be one the actor holds at
    organization scope. Nothing here reads the role's key, name, ``is_system``
    or a rank, so a custom clone of a seeded role is granting-equivalent.

    Must be called inside the transaction that writes the grant, exactly like
    :func:`resolve_assignable_role`.
    """
    resolved = resolve_assignable_role(
        role, organization=organization, scope_type="organization"
    )
    actor_codes = organization_permission_codes(user=actor, organization=organization)
    if not permission_codes_for_role(resolved) <= actor_codes:
        raise ValidationError(
            "You cannot grant a role that reaches beyond your own permissions.",
            code=GRANT_NOT_PERMITTED,
        )
    return resolved


def external_permission_allowlist() -> frozenset[str]:
    """The maximum permission set an external membership may hold.

    Phase 3 ships the constant; the resolver's read-time use of it arrives with
    Phase 6 enforcement.
    """
    return EXTERNAL_PERMISSION_ALLOWLIST

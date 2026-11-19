"""Access-control services.

Phase 1 ships exactly one: the runtime wrapper around the provisioning
implementation, so ``create_organization`` and ``access/0005`` share one code
path. The authorization resolver, ``resolve_assignable_role`` and the grant
helpers belong to later phases and are deliberately absent.
"""

from __future__ import annotations

from .models import Role, RolePermission
from .provisioning import provision_organization_roles as _provision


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

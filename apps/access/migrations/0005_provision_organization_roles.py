# Stage E (migration plan §3.4): create one organization-owned instance of every
# System Role template for every existing organization.

from django.db import migrations

from apps.access.presets import SYSTEM_ROLE_PRESETS
from apps.access.provisioning import (
    provision_organization_roles,
    remove_provisioned_role_instances,
)


def provision_for_existing_organizations(apps, schema_editor):
    """Give each organization its own copy of each template.

    Idempotent on ``(organization, key)``. Only existing rows are read, and the
    instance is fully independent of the global template.
    """
    Organization = apps.get_model("organizations", "Organization")
    Role = apps.get_model("access", "Role")
    RolePermission = apps.get_model("access", "RolePermission")

    for organization in Organization.objects.order_by("pk").iterator():
        provision_organization_roles(
            organization=organization,
            role_model=Role,
            role_permission_model=RolePermission,
        )


def remove_provisioned_instances(apps, schema_editor):
    """Remove only the instances this migration created.

    An organization role whose key merely matches a seeded one is preserved:
    removal requires the row to still equal the preset (``is_system=True``, the
    same definition and the same permission rows), so a pre-existing or
    tenant-edited role is never deleted. Each organization's instances are
    checked for outside references before anything is deleted; a reference
    refuses the rollback instead of cascading.
    """
    Organization = apps.get_model("organizations", "Organization")
    Role = apps.get_model("access", "Role")
    RolePermission = apps.get_model("access", "RolePermission")

    for organization in Organization.objects.order_by("pk").iterator():
        remove_provisioned_role_instances(
            organization=organization,
            presets=SYSTEM_ROLE_PRESETS,
            role_model=Role,
            role_permission_model=RolePermission,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0004_seed_system_roles"),
        ("organizations", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(
            provision_for_existing_organizations,
            remove_provisioned_instances,
        ),
    ]

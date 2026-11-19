# Stage E (migration plan §3.4): create one organization-owned instance of every
# System Role template for every existing organization.

from django.db import migrations

from apps.access.presets import SYSTEM_ROLE_KEYS
from apps.access.provisioning import (
    provision_organization_roles,
    remove_organization_role_instances,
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

    Refuses rather than cascading when an instance is referenced elsewhere.
    """
    Organization = apps.get_model("organizations", "Organization")
    Role = apps.get_model("access", "Role")

    for organization in Organization.objects.order_by("pk").iterator():
        remove_organization_role_instances(
            organization=organization,
            keys=SYSTEM_ROLE_KEYS,
            role_model=Role,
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

# Stage E (migration plan §3.3): seed the eight global System Role templates
# (organization_id IS NULL, is_system=True) and their RolePermission rows.

from django.db import migrations

from apps.access.presets import SYSTEM_ROLE_PRESETS
from apps.access.provisioning import remove_seeded_system_roles


def seed_system_roles(apps, schema_editor):
    """Create the eight templates this migration owns. Idempotent by key.

    A template that already exists is left exactly as it is — definition and
    permission rows — instead of being overwritten. It was not written here, and
    a rollback can only preserve what it can prove it created.
    """
    Role = apps.get_model("access", "Role")
    RolePermission = apps.get_model("access", "RolePermission")
    Permission = apps.get_model("access", "Permission")

    for preset in SYSTEM_ROLE_PRESETS:
        template, created = Role.objects.get_or_create(
            key=preset.key,
            organization__isnull=True,
            defaults={
                "name": preset.name,
                "description": preset.description,
                "scope_type": preset.scope_type,
                "is_system": True,
                "is_active": True,
            },
        )
        if not created:
            continue
        permission_ids = Permission.objects.filter(
            code__in=preset.permission_codes
        ).values_list("code", flat=True)
        for code in permission_ids:
            RolePermission.objects.get_or_create(role=template, permission_id=code)


def unseed_system_roles(apps, schema_editor):
    """Delete only the templates this migration wrote.

    A template whose definition or permission rows no longer match the preset
    was not created here (or has been changed since), so it is preserved and the
    rest of the rollback proceeds. A referenced template refuses the removal
    rather than cascading the reference, and nothing is deleted before every
    candidate has been checked.
    """
    Role = apps.get_model("access", "Role")
    RolePermission = apps.get_model("access", "RolePermission")
    remove_seeded_system_roles(
        presets=SYSTEM_ROLE_PRESETS,
        role_model=Role,
        role_permission_model=RolePermission,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0002_role_organization"),
        ("access", "0003_seed_permissions"),
        ("organizations", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_system_roles, unseed_system_roles),
    ]

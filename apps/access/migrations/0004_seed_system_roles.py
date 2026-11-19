# Stage E (migration plan §3.3): seed the eight global System Role templates
# (organization_id IS NULL, is_system=True) and their RolePermission rows.

from django.db import migrations

from apps.access.presets import SYSTEM_ROLE_KEYS, SYSTEM_ROLE_PRESETS


def seed_system_roles(apps, schema_editor):
    """Create or refresh the eight templates. Idempotent by key."""
    Role = apps.get_model("access", "Role")
    RolePermission = apps.get_model("access", "RolePermission")
    Permission = apps.get_model("access", "Permission")

    for preset in SYSTEM_ROLE_PRESETS:
        template, _ = Role.objects.update_or_create(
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
        # Replace the template's rows so a re-run converges on the preset.
        RolePermission.objects.filter(role=template).delete()
        permission_ids = Permission.objects.filter(
            code__in=preset.permission_codes
        ).values_list("code", flat=True)
        for code in permission_ids:
            RolePermission.objects.get_or_create(role=template, permission_id=code)


def unseed_system_roles(apps, schema_editor):
    """Delete only the templates and permission rows this migration introduces."""
    Role = apps.get_model("access", "Role")
    Role.objects.filter(
        organization__isnull=True, key__in=list(SYSTEM_ROLE_KEYS)
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0002_role_organization"),
        ("access", "0003_seed_permissions"),
        ("organizations", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_system_roles, unseed_system_roles),
    ]

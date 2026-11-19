# Stage E (migration plan §3.2): seed the permission catalog from catalog.py.

from django.db import migrations

from apps.access.catalog import PERMISSIONS


def seed_permissions(apps, schema_editor):
    """Create or refresh every catalog permission. Idempotent by code."""
    Permission = apps.get_model("access", "Permission")
    for code, description, category, scope_type in PERMISSIONS:
        Permission.objects.update_or_create(
            code=code,
            defaults={
                "description": description,
                "category": category,
                "scope_type": scope_type,
            },
        )


def unseed_permissions(apps, schema_editor):
    """Delete only the codes this migration introduces; nothing else."""
    Permission = apps.get_model("access", "Permission")
    Permission.objects.filter(code__in=[code for code, *_ in PERMISSIONS]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0002_role_organization"),
    ]

    operations = [
        migrations.RunPython(seed_permissions, unseed_permissions),
    ]

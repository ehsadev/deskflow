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
    """Delete only the catalog rows this migration wrote, and nothing linked.

    Reverse order removes the seeded templates (0004) and organization instances
    (0005) first, taking their ``RolePermission`` rows with them. A catalog row
    that is still linked after that belongs to a role this migration did not
    create; deleting it would cascade that tenant link away, so it is preserved.
    A row whose description, category or scope no longer match the catalog was
    not written by this migration either, and is likewise preserved.

    Nothing here can destroy data it does not own: the rollback may leave rows
    behind, but it never cascades a link it did not create.
    """
    Permission = apps.get_model("access", "Permission")
    RolePermission = apps.get_model("access", "RolePermission")
    definitions = {
        code: (description, category, scope_type)
        for code, description, category, scope_type in PERMISSIONS
    }

    deletable: list[str] = []
    for permission in Permission.objects.filter(code__in=list(definitions)):
        if (permission.description, permission.category, permission.scope_type) != (
            definitions[permission.code]
        ):
            continue
        if RolePermission.objects.filter(permission_id=permission.code).exists():
            continue
        deletable.append(permission.code)

    Permission.objects.filter(code__in=deletable).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0002_role_organization"),
    ]

    operations = [
        migrations.RunPython(seed_permissions, unseed_permissions),
    ]

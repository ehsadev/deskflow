"""Phase 3 for `projects.ProjectMembership` (migration plan §5.3).

Expand → backfill → enforce in one migration, because the three steps belong to
the same app-owned field:

1. add `is_active` (default `True`),
2. rename the legacy string to `legacy_role` and make it nullable,
3. add the nullable `role` FK to `access.Role` with `PROTECT`,
4. map every legacy value to **the project organization's own** role instance
   (`lead` → `project_lead`, `member` → `project_contributor`), asserting the
   tenant and the exact `scope_type` and failing loudly on an unknown value,
5. enforce `role` as non-nullable.

No global template can be assigned: the lookup is always scoped by
`organization_id`, and the assertions below refuse a template reference even if
one appeared another way. Reverse restores every `legacy_role` from the FK's key.
"""

from __future__ import annotations

import django.db.models.deletion
from django.db import migrations, models

CHUNK = 500

PROJECT_ROLE_KEYS: dict[str, str] = {
    "lead": "project_lead",
    "member": "project_contributor",
}

PROJECT_LEGACY_VALUES: dict[str, str] = {
    key: value for value, key in PROJECT_ROLE_KEYS.items()
}


class BackfillError(RuntimeError):
    """A row cannot be mapped, so the migration must stop."""


def _role_instances(Role, alias) -> dict[tuple, object]:
    instances = {}
    for role in (
        Role.objects.using(alias)
        .filter(organization__isnull=False)
        .order_by("pk")
        .iterator(chunk_size=CHUNK)
    ):
        instances[(role.organization_id, role.key)] = role
    return instances


def forwards(apps, schema_editor):
    ProjectMembership = apps.get_model("projects", "ProjectMembership")
    Role = apps.get_model("access", "Role")
    alias = schema_editor.connection.alias

    roles = _role_instances(Role, alias)

    rows = (
        ProjectMembership.objects.using(alias)
        .order_by("pk")
        .values_list("pk", "legacy_role", "role_id", "project_id")
    )
    project_organizations = dict(
        apps.get_model("projects", "Project")
        .objects.using(alias)
        .values_list("id", "organization_id")
        .iterator(chunk_size=CHUNK)
    )

    for membership_id, legacy_role, role_id, project_id in rows.iterator(
        chunk_size=CHUNK
    ):
        if role_id is not None:
            continue
        key = PROJECT_ROLE_KEYS.get(legacy_role)
        if key is None:
            raise BackfillError(
                "projects.ProjectMembership "
                f"id={membership_id} has unknown legacy_role={legacy_role!r}; "
                "refusing to substitute a default."
            )
        organization_id = project_organizations.get(project_id)
        if organization_id is None:
            raise BackfillError(
                "projects.ProjectMembership "
                f"id={membership_id} has no project to derive a tenant from."
            )
        role = roles.get((organization_id, key))
        if role is None:
            raise BackfillError(
                "projects.ProjectMembership "
                f"id={membership_id} has no organization-owned role key={key!r} "
                f"in organization={organization_id}."
            )
        if role.organization_id != organization_id:
            raise BackfillError(
                "projects.ProjectMembership "
                f"id={membership_id} resolved a role owned by another tenant."
            )
        if role.scope_type != "project":
            raise BackfillError(
                "projects.ProjectMembership "
                f"id={membership_id} resolved a {role.scope_type!r}-scoped role."
            )
        ProjectMembership.objects.using(alias).filter(pk=membership_id).update(
            role_id=role.pk
        )

    unresolved = (
        ProjectMembership.objects.using(alias).filter(role__isnull=True).count()
    )
    if unresolved:
        raise BackfillError(
            f"projects.ProjectMembership has {unresolved} row(s) with no role."
        )
    template_refs = (
        ProjectMembership.objects.using(alias)
        .filter(role__organization__isnull=True)
        .count()
    )
    if template_refs:
        raise BackfillError(
            f"projects.ProjectMembership references {template_refs} template role(s)."
        )
    wrong_tenant = (
        ProjectMembership.objects.using(alias)
        .exclude(role__organization_id=models.F("project__organization_id"))
        .count()
    )
    if wrong_tenant:
        raise BackfillError(
            f"projects.ProjectMembership has {wrong_tenant} cross-tenant role(s)."
        )


def backwards(apps, schema_editor):
    """Restore the pre-Phase-3 strings, or refuse before changing any row.

    A custom role cannot be expressed as ``lead``/``member``, so the reverse
    stops with the affected ids and the remedy instead of truncating a key or
    choosing a legacy value the role never had. The check runs before the first
    write, so a refusal leaves every row — and every role and permission — as it
    was.
    """
    ProjectMembership = apps.get_model("projects", "ProjectMembership")
    alias = schema_editor.connection.alias

    unsupported = (
        ProjectMembership.objects.using(alias)
        .filter(role__isnull=False)
        .exclude(role__key__in=list(PROJECT_LEGACY_VALUES))
    )
    unsupported_count = unsupported.count()
    if unsupported_count:
        samples = ", ".join(
            f"id={pk} key={key!r}"
            for pk, key in unsupported.order_by("pk").values_list("pk", "role__key")[
                :10
            ]
        )
        raise BackfillError(
            "Phase 3 cannot be reversed safely: "
            f"{unsupported_count} projects.ProjectMembership row(s) hold a role "
            f"with no legacy value (e.g. {samples}); reassign them to a seeded "
            "project role first. No row was changed."
        )

    rows = (
        ProjectMembership.objects.using(alias)
        .filter(role__isnull=False)
        .order_by("pk")
        .values_list("pk", "role__key")
    )
    for membership_id, key in rows.iterator(chunk_size=CHUNK):
        ProjectMembership.objects.using(alias).filter(pk=membership_id).update(
            legacy_role=PROJECT_LEGACY_VALUES[key]
        )


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0003_backfill_projectteam"),
        ("access", "0005_provision_organization_roles"),
    ]

    operations = [
        migrations.AddField(
            model_name="projectmembership",
            name="is_active",
            field=models.BooleanField(default=True),
        ),
        migrations.RenameField(
            model_name="projectmembership",
            old_name="role",
            new_name="legacy_role",
        ),
        migrations.AlterField(
            model_name="projectmembership",
            name="legacy_role",
            field=models.CharField(
                blank=True,
                choices=[("lead", "Lead"), ("member", "Member")],
                max_length=16,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="projectmembership",
            name="role",
            field=models.ForeignKey(
                help_text=(
                    "An active, project-scoped role owned by the project's "
                    "organization."
                ),
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="project_memberships",
                to="access.role",
            ),
        ),
        migrations.RunPython(forwards, backwards),
        migrations.AlterField(
            model_name="projectmembership",
            name="role",
            field=models.ForeignKey(
                help_text=(
                    "An active, project-scoped role owned by the project's "
                    "organization."
                ),
                on_delete=django.db.models.deletion.PROTECT,
                related_name="project_memberships",
                to="access.role",
            ),
        ),
    ]

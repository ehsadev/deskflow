"""Phase 3 for `teams.TeamMembership` (migration plan §5.3).

Same three-step shape as `projects/0004`: drop the legacy string CHECK, rename
the column to a nullable `legacy_role`, add `is_active` and the nullable `role`
FK, map every row to **the team organization's own** role instance
(`manager` → `team_manager`, `member` → `team_member`), assert tenant, scope and
the absence of template references, then enforce `role` as non-nullable.

Reverse restores every `legacy_role` from the FK's key.
"""

from __future__ import annotations

import django.db.models.deletion
from django.db import migrations, models

CHUNK = 500

TEAM_ROLE_KEYS: dict[str, str] = {
    "manager": "team_manager",
    "member": "team_member",
}

TEAM_LEGACY_VALUES: dict[str, str] = {
    key: value for value, key in TEAM_ROLE_KEYS.items()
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
    TeamMembership = apps.get_model("teams", "TeamMembership")
    Role = apps.get_model("access", "Role")
    alias = schema_editor.connection.alias

    roles = _role_instances(Role, alias)
    team_organizations = dict(
        apps.get_model("teams", "Team")
        .objects.using(alias)
        .values_list("id", "organization_id")
        .iterator(chunk_size=CHUNK)
    )

    rows = (
        TeamMembership.objects.using(alias)
        .order_by("pk")
        .values_list("pk", "legacy_role", "role_id", "team_id")
    )
    for membership_id, legacy_role, role_id, team_id in rows.iterator(chunk_size=CHUNK):
        if role_id is not None:
            continue
        key = TEAM_ROLE_KEYS.get(legacy_role)
        if key is None:
            raise BackfillError(
                "teams.TeamMembership "
                f"id={membership_id} has unknown legacy_role={legacy_role!r}; "
                "refusing to substitute a default."
            )
        organization_id = team_organizations.get(team_id)
        if organization_id is None:
            raise BackfillError(
                "teams.TeamMembership "
                f"id={membership_id} has no team to derive a tenant from."
            )
        role = roles.get((organization_id, key))
        if role is None:
            raise BackfillError(
                "teams.TeamMembership "
                f"id={membership_id} has no organization-owned role key={key!r} "
                f"in organization={organization_id}."
            )
        if role.organization_id != organization_id:
            raise BackfillError(
                "teams.TeamMembership "
                f"id={membership_id} resolved a role owned by another tenant."
            )
        if role.scope_type != "team":
            raise BackfillError(
                "teams.TeamMembership "
                f"id={membership_id} resolved a {role.scope_type!r}-scoped role."
            )
        TeamMembership.objects.using(alias).filter(pk=membership_id).update(
            role_id=role.pk
        )

    unresolved = TeamMembership.objects.using(alias).filter(role__isnull=True).count()
    if unresolved:
        raise BackfillError(
            f"teams.TeamMembership has {unresolved} row(s) with no role."
        )
    template_refs = (
        TeamMembership.objects.using(alias)
        .filter(role__organization__isnull=True)
        .count()
    )
    if template_refs:
        raise BackfillError(
            f"teams.TeamMembership references {template_refs} template role(s)."
        )
    wrong_tenant = (
        TeamMembership.objects.using(alias)
        .exclude(role__organization_id=models.F("team__organization_id"))
        .count()
    )
    if wrong_tenant:
        raise BackfillError(
            f"teams.TeamMembership has {wrong_tenant} cross-tenant role(s)."
        )


def backwards(apps, schema_editor):
    """Restore the pre-Phase-3 strings, or refuse before changing any row.

    Same rule as the other two apps: a custom role has no ``manager``/``member``
    equivalent, so the reverse reports the affected ids and the remedy rather
    than guessing. The whole check runs before the first write.
    """
    TeamMembership = apps.get_model("teams", "TeamMembership")
    alias = schema_editor.connection.alias

    unsupported = (
        TeamMembership.objects.using(alias)
        .filter(role__isnull=False)
        .exclude(role__key__in=list(TEAM_LEGACY_VALUES))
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
            f"{unsupported_count} teams.TeamMembership row(s) hold a role with no "
            f"legacy value (e.g. {samples}); reassign them to a seeded team role "
            "first. No row was changed."
        )

    rows = (
        TeamMembership.objects.using(alias)
        .filter(role__isnull=False)
        .order_by("pk")
        .values_list("pk", "role__key")
    )
    for membership_id, key in rows.iterator(chunk_size=CHUNK):
        TeamMembership.objects.using(alias).filter(pk=membership_id).update(
            legacy_role=TEAM_LEGACY_VALUES[key]
        )


class Migration(migrations.Migration):
    dependencies = [
        ("teams", "0001_initial"),
        ("access", "0005_provision_organization_roles"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="teammembership",
            name="team_membership_role_valid",
        ),
        migrations.RenameField(
            model_name="teammembership",
            old_name="role",
            new_name="legacy_role",
        ),
        migrations.AlterField(
            model_name="teammembership",
            name="legacy_role",
            field=models.CharField(
                blank=True,
                choices=[("manager", "Manager"), ("member", "Member")],
                max_length=16,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="teammembership",
            name="is_active",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="teammembership",
            name="role",
            field=models.ForeignKey(
                help_text=(
                    "An active, team-scoped role owned by the team's organization."
                ),
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="team_memberships",
                to="access.role",
            ),
        ),
        migrations.RunPython(forwards, backwards),
        migrations.AlterField(
            model_name="teammembership",
            name="role",
            field=models.ForeignKey(
                help_text=(
                    "An active, team-scoped role owned by the team's organization."
                ),
                on_delete=django.db.models.deletion.PROTECT,
                related_name="team_memberships",
                to="access.role",
            ),
        ),
    ]

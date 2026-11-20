"""Enforce the compatibility contract of `TeamMembership.legacy_role`.

Same rule as the other two apps (migration plan §5.4): a documented legacy value
or nothing at all, never a role key. A custom team role keyed ``member`` is a
custom role, not the legacy team member, and an old reader must not be able to
make that mistake.
"""

from __future__ import annotations

from django.db import migrations, models


def forwards(apps, schema_editor):
    TeamMembership = apps.get_model("teams", "TeamMembership")
    alias = schema_editor.connection.alias
    bad = (
        TeamMembership.objects.using(alias)
        .exclude(legacy_role__isnull=True)
        .exclude(legacy_role__in=["manager", "member"])
    )
    count = bad.count()
    if count:
        samples = ", ".join(
            f"id={pk} legacy_role={value!r}"
            for pk, value in bad.order_by("pk").values_list("pk", "legacy_role")[:10]
        )
        raise RuntimeError(
            "teams.TeamMembership.legacy_role holds a value that is not a legacy "
            f"role ({count} row(s): {samples}). Project the role through "
            "apps.access.legacy and re-run this migration."
        )


class Migration(migrations.Migration):
    dependencies = [("teams", "0002_membership_role_fk")]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="teammembership",
            constraint=models.CheckConstraint(
                condition=models.Q(legacy_role__isnull=True)
                | models.Q(legacy_role__in=["manager", "member"]),
                name="team_membership_legacy_role_representable",
            ),
        ),
    ]

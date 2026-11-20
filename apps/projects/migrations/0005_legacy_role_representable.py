"""Enforce the compatibility contract of `ProjectMembership.legacy_role`.

Same rule as `organizations/0005` (migration plan §5.4): the column holds a
documented legacy value or nothing at all, never a role key. A custom project
role keyed ``lead`` is a custom role, not a legacy lead, and an old reader must
not be able to make that mistake.
"""

from __future__ import annotations

from django.db import migrations, models


def forwards(apps, schema_editor):
    ProjectMembership = apps.get_model("projects", "ProjectMembership")
    alias = schema_editor.connection.alias
    bad = (
        ProjectMembership.objects.using(alias)
        .exclude(legacy_role__isnull=True)
        .exclude(legacy_role__in=["lead", "member"])
    )
    count = bad.count()
    if count:
        samples = ", ".join(
            f"id={pk} legacy_role={value!r}"
            for pk, value in bad.order_by("pk").values_list("pk", "legacy_role")[:10]
        )
        raise RuntimeError(
            "projects.ProjectMembership.legacy_role holds a value that is not a "
            f"legacy role ({count} row(s): {samples}). Project the role through "
            "apps.access.legacy and re-run this migration."
        )


class Migration(migrations.Migration):
    dependencies = [("projects", "0004_membership_role_fk")]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="projectmembership",
            constraint=models.CheckConstraint(
                condition=models.Q(legacy_role__isnull=True)
                | models.Q(legacy_role__in=["lead", "member"]),
                name="project_membership_legacy_role_representable",
            ),
        ),
    ]

"""Enforce the compatibility contract of `Membership.legacy_role` (plan §5.4).

The column exists only so a pre-Phase-3 process keeps working during a rolling
restart and so the reverse migration can restore the old strings. It may
therefore hold one of the documented legacy values, or nothing at all when the
assigned role has no legacy representation. It may never hold a role key: keys
are up to 64 characters, are tenant-chosen, and an old reader would interpret an
arbitrary key as a legacy role.

The Phase 3 writes already project the value (`apps.access.legacy`); this makes
the same rule a database fact, so a later writer cannot reintroduce the defect.
Every existing row already satisfies it, which the backfill asserts.
"""

from __future__ import annotations

from django.db import migrations, models


def forwards(apps, schema_editor):
    """Refuse to add the constraint if an unrepresentable value already exists."""
    Membership = apps.get_model("organizations", "Membership")
    alias = schema_editor.connection.alias
    bad = (
        Membership.objects.using(alias)
        .exclude(legacy_role__isnull=True)
        .exclude(legacy_role__in=["owner", "admin", "member"])
    )
    count = bad.count()
    if count:
        samples = ", ".join(
            f"id={pk} legacy_role={value!r}"
            for pk, value in bad.order_by("pk").values_list("pk", "legacy_role")[:10]
        )
        raise RuntimeError(
            "organizations.Membership.legacy_role holds a value that is not a "
            f"legacy role ({count} row(s): {samples}). Project the role through "
            "apps.access.legacy and re-run this migration."
        )


class Migration(migrations.Migration):
    dependencies = [("organizations", "0004_organization_role_enforce")]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="membership",
            constraint=models.CheckConstraint(
                condition=models.Q(legacy_role__isnull=True)
                | models.Q(legacy_role__in=["owner", "admin", "member"]),
                name="membership_legacy_role_representable",
            ),
        ),
    ]

"""Stage D (migration plan §5.2): expand `organizations.Membership`.

Every operation here is additive or widening, so no existing row becomes
invalid:

* the `membership_role_valid` string CHECK is dropped,
* `role` is renamed to `legacy_role` and becomes nullable (an external member
  never carries one),
* the nullable `organization_role` FK to `access.Role` is added with `PROTECT`,
* `membership_type` (default `internal`) and `authorization_version` are added,
* `MembershipTransition` is created.

The invariant "internal requires a role, external forbids one" is **not** added
here: it is a row-local CHECK that waits for the backfill in `0003` and is added
by `0004`. No application model is imported into this migration.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

import apps.core.identifiers


class Migration(migrations.Migration):
    dependencies = [
        ("organizations", "0001_initial"),
        ("access", "0002_role_organization"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="membership",
            name="membership_role_valid",
        ),
        migrations.RenameField(
            model_name="membership",
            old_name="role",
            new_name="legacy_role",
        ),
        migrations.AlterField(
            model_name="membership",
            name="legacy_role",
            field=models.CharField(
                blank=True,
                choices=[
                    ("owner", "Owner"),
                    ("admin", "Administrator"),
                    ("member", "Member"),
                ],
                max_length=16,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="membership",
            name="organization_role",
            field=models.ForeignKey(
                blank=True,
                help_text=(
                    "NULL for an external membership only; never a global template."
                ),
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="organization_memberships",
                to="access.role",
            ),
        ),
        migrations.AddField(
            model_name="membership",
            name="membership_type",
            field=models.CharField(
                choices=[("internal", "Internal"), ("external", "External")],
                default="internal",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="membership",
            name="authorization_version",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddConstraint(
            model_name="membership",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    membership_type__in=["internal", "external"],
                ),
                name="membership_type_valid",
            ),
        ),
        migrations.CreateModel(
            name="MembershipTransition",
            fields=[
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "id",
                    models.UUIDField(
                        default=apps.core.identifiers.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "previous_type",
                    models.CharField(
                        choices=[("internal", "Internal"), ("external", "External")],
                        max_length=16,
                    ),
                ),
                (
                    "new_type",
                    models.CharField(
                        choices=[("internal", "Internal"), ("external", "External")],
                        max_length=16,
                    ),
                ),
                ("revoked_assignments", models.JSONField(blank=True, default=dict)),
                ("reason", models.TextField()),
                (
                    "actor",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="performed_membership_transitions",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "granted_role",
                    models.ForeignKey(
                        blank=True,
                        help_text=(
                            "Set only for external → internal; NULL when converting "
                            "out."
                        ),
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="granted_transitions",
                        to="access.role",
                    ),
                ),
                (
                    "membership",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="transitions",
                        to="organizations.membership",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="membership_transitions",
                        to="organizations.organization",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="membership_transitions",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at"],
            },
        ),
        migrations.AddConstraint(
            model_name="membershiptransition",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    previous_type__in=["internal", "external"],
                    new_type__in=["internal", "external"],
                ),
                name="membership_transition_type_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="membershiptransition",
            constraint=models.CheckConstraint(
                condition=~models.Q(previous_type=models.F("new_type")),
                name="membership_transition_changes_type",
            ),
        ),
        migrations.AddConstraint(
            model_name="membershiptransition",
            constraint=models.CheckConstraint(
                condition=models.Q(new_type="external", granted_role__isnull=True)
                | models.Q(new_type="internal", granted_role__isnull=False),
                name="membership_transition_granted_role_matches_type",
            ),
        ),
        migrations.AddConstraint(
            model_name="membershiptransition",
            constraint=models.CheckConstraint(
                condition=~models.Q(reason=""),
                name="membership_transition_reason_not_empty",
            ),
        ),
    ]

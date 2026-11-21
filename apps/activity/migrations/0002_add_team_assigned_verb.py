from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    """Register the ``team_assigned`` verb (migration plan §6.3).

    ``activity_verb_valid`` is the database half of ``ActivityVerb``; adding an
    enum member without this migration would make the first team-assignment
    activity fail with a ``DataError``.
    """

    dependencies = [
        ("activity", "0001_initial"),
        ("organizations", "0005_legacy_role_representable"),
        ("projects", "0005_legacy_role_representable"),
        ("tasks", "0001_initial"),
        ("tickets", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="activity",
            name="activity_verb_valid",
        ),
        migrations.AlterField(
            model_name="activity",
            name="verb",
            field=models.CharField(
                choices=[
                    ("created", "Created"),
                    ("updated", "Updated"),
                    ("status_changed", "Status changed"),
                    ("assigned", "Assigned"),
                    ("team_assigned", "Team assigned"),
                    ("commented", "Commented"),
                    ("member_added", "Member added"),
                    ("member_removed", "Member removed"),
                    ("resolved", "Resolved"),
                    ("closed", "Closed"),
                    ("reopened", "Reopened"),
                ],
                max_length=32,
            ),
        ),
        migrations.AddConstraint(
            model_name="activity",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "verb__in",
                        [
                            "created",
                            "updated",
                            "status_changed",
                            "assigned",
                            "team_assigned",
                            "commented",
                            "member_added",
                            "member_removed",
                            "resolved",
                            "closed",
                            "reopened",
                        ],
                    )
                ),
                name="activity_verb_valid",
            ),
        ),
    ]

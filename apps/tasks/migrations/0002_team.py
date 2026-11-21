import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    """Add ``Task.team`` (migration plan §6.1).

    Nullable **only** to admit rows that pre-date Phase 4; the application
    requires a team on every new task. ``PROTECT`` is the database expression of
    "a team cannot be removed while tasks reference it" (design §5.9). The
    index serves the assignment and visibility queries the phase introduces.
    """

    dependencies = [
        ("organizations", "0005_legacy_role_representable"),
        ("projects", "0005_legacy_role_representable"),
        ("tasks", "0001_initial"),
        ("teams", "0003_legacy_role_representable"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="task",
            name="team",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="tasks",
                to="teams.team",
            ),
        ),
        migrations.AddIndex(
            model_name="task",
            index=models.Index(fields=["team", "status"], name="task_team_status_idx"),
        ),
    ]

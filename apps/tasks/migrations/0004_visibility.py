"""Add the inert task visibility/publication schema (migration plan §7.1).

Phase 5 adds columns only. Nothing reads them: there is no publish service, no
endpoint, no serializer field and no queryset filter, and no existing content is
published. Every pre-existing row gets ``visibility="internal"`` with no
publication timestamp and no publisher, which is exactly the state §7.2 then
asserts.

``task_publication_consistent`` makes the half-published state unrepresentable:
client visibility requires a publication timestamp and a non-empty
``client_title``, and every other visibility requires both publication columns to
be null. ``task_visibility_valid`` closes the enum in PostgreSQL because
``choices`` are validation metadata, not a constraint.
"""

from __future__ import annotations

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("tasks", "0003_backfill_task_team"),
    ]

    operations = [
        migrations.AddField(
            model_name="task",
            name="visibility",
            field=models.CharField(
                choices=[
                    ("internal", "Internal"),
                    ("project", "Project"),
                    ("client", "Client"),
                ],
                default="internal",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="task",
            name="published_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="task",
            name="published_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="published_tasks",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="task",
            name="client_title",
            field=models.CharField(blank=True, default="", max_length=200),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="task",
            name="client_summary",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddConstraint(
            model_name="task",
            constraint=models.CheckConstraint(
                condition=models.Q(visibility__in=["internal", "project", "client"]),
                name="task_visibility_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="task",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(visibility="client", published_at__isnull=False)
                    & ~models.Q(client_title="")
                )
                | (
                    ~models.Q(visibility="client")
                    & models.Q(published_at__isnull=True, published_by__isnull=True)
                ),
                name="task_publication_consistent",
            ),
        ),
        migrations.AddIndex(
            model_name="task",
            index=models.Index(
                fields=["visibility", "published_at"], name="task_visibility_idx"
            ),
        ),
    ]

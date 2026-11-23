"""Add the inert comment and activity visibility schema (plan §7.1).

``Comment`` gains the publication state a task has, minus the client title: a
comment has no such column and this migration does not invent one, so
``comment_publication_consistent`` is the task CHECK with the title clause
removed and a published comment is readable through its existing ``body``.

The comment vocabulary is a separate invariant from the publication state
(``comment_visibility_valid``), so an invalid value is reported by the constraint
that names it rather than by a publication predicate whose branch happens to
fall through.

``comment_has_exactly_one_target`` and ``comment_body_not_empty`` are untouched:
adding publication columns neither relaxes nor widens the parent contract.

``Activity`` gets the two flags only. Raw ``metadata`` is never published; a
client-facing summary is a separate non-null column where ``""`` means "no
summary", so no reader has to distinguish ``NULL`` from an empty string.
"""

from __future__ import annotations

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("activity", "0002_add_team_assigned_verb"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="comment",
            name="visibility",
            field=models.CharField(
                choices=[("internal", "Internal"), ("client", "Client")],
                default="internal",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="comment",
            name="published_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="comment",
            name="published_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="published_comments",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddConstraint(
            model_name="comment",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(visibility="client", published_at__isnull=False)
                    | (
                        ~models.Q(visibility="client")
                        & models.Q(published_at__isnull=True, published_by__isnull=True)
                    )
                ),
                name="comment_publication_consistent",
            ),
        ),
        migrations.AddConstraint(
            model_name="comment",
            constraint=models.CheckConstraint(
                condition=models.Q(visibility__in=["internal", "client"]),
                name="comment_visibility_valid",
            ),
        ),
        migrations.AddField(
            model_name="activity",
            name="is_client_visible",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="activity",
            name="client_summary",
            field=models.TextField(blank=True, default=""),
        ),
    ]

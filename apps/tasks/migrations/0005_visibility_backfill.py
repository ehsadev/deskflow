"""Assert the visibility defaults are the only task state that exists (plan §7.2).

This data migration writes nothing. ``tasks/0004`` adds the columns with their
defaults, so every pre-existing row already holds the required initial state, and
requirement 8.15 forbids publishing existing content. A bulk ``UPDATE`` that only
re-states the default would be a second write path whose failure mode — silently
resetting a deliberately published row — is worse than the assertion it replaces.

A non-zero count means either the schema default was bypassed or content was
published between ``0004`` and ``0005``; both need an operator decision, so the
migration raises before it is recorded as applied. The reverse is a no-op: the
forward wrote no rows, so there is nothing to restore and nothing to claim.
"""

from __future__ import annotations

from django.db import migrations, models


def forwards(apps, schema_editor):
    Task = apps.get_model("tasks", "Task")
    alias = schema_editor.connection.alias
    tasks = Task.objects.using(alias)

    counts = {
        "published_at": tasks.filter(published_at__isnull=False).count(),
        "published_by": tasks.filter(published_by__isnull=False).count(),
        "non_internal_visibility": tasks.exclude(visibility="internal").count(),
        "non_empty_client_title": tasks.exclude(client_title="").count(),
    }
    if not any(counts.values()):
        return

    offenders = tasks.filter(
        models.Q(published_at__isnull=False)
        | models.Q(published_by__isnull=False)
        | ~models.Q(visibility="internal")
        | ~models.Q(client_title="")
    ).order_by("pk")
    samples = ", ".join(
        f"id={pk} visibility={visibility!r} published_at={published_at} "
        f"published_by={published_by_id} client_title={client_title!r}"
        for pk, visibility, published_at, published_by_id, client_title in (
            offenders.values_list(
                "pk", "visibility", "published_at", "published_by_id", "client_title"
            )[:10]
        )
    )
    raise RuntimeError(
        "tasks.0005_visibility_backfill found task content that is already "
        f"client-facing: published_at={counts['published_at']}, "
        f"published_by={counts['published_by']}, "
        f"non_internal_visibility={counts['non_internal_visibility']}, "
        f"non_empty_client_title={counts['non_empty_client_title']}. Phase 5 "
        "publishes nothing, so the schema default was bypassed or content was "
        f"published after tasks/0004. Samples: {samples}. Resolve the rows "
        "before re-running the migration; this migration will not repair them."
    )


class Migration(migrations.Migration):
    dependencies = [("tasks", "0004_visibility")]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]

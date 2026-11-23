"""Assert the visibility defaults are the only activity state (plan §7.2).

This data migration writes nothing, exactly like ``tasks/0005``. ``activity/0003``
adds the columns with their defaults, so every pre-existing comment is
``visibility="internal"`` with no publication state, and every pre-existing
activity is not client-visible.

A non-zero count means the schema default was bypassed or content was published
between ``0003`` and ``0004``; both need an operator decision, so the migration
raises before it is recorded as applied rather than normalising the evidence
away. The reverse is ``RunPython.noop``: nothing was written, so there is nothing
to undo.
"""

from __future__ import annotations

from django.db import migrations, models


def forwards(apps, schema_editor):
    Comment = apps.get_model("activity", "Comment")
    Activity = apps.get_model("activity", "Activity")
    alias = schema_editor.connection.alias

    comments = Comment.objects.using(alias)
    activities = Activity.objects.using(alias)

    counts = {
        "comment_published_at": comments.filter(published_at__isnull=False).count(),
        "comment_published_by": comments.filter(published_by__isnull=False).count(),
        "comment_non_internal_visibility": comments.exclude(
            visibility="internal"
        ).count(),
        "activity_client_visible": activities.filter(is_client_visible=True).count(),
    }
    if not any(counts.values()):
        return

    samples = ", ".join(
        f"comment id={pk} visibility={visibility!r} published_at={published_at} "
        f"published_by={published_by_id}"
        for pk, visibility, published_at, published_by_id in (
            comments.filter(
                models.Q(published_at__isnull=False)
                | models.Q(published_by__isnull=False)
                | ~models.Q(visibility="internal")
            )
            .order_by("pk")
            .values_list("pk", "visibility", "published_at", "published_by_id")[:10]
        )
    )
    activity_samples = ", ".join(
        f"id={pk}"
        for pk in activities.filter(is_client_visible=True)
        .order_by("pk")
        .values_list("pk", flat=True)[:10]
    )
    raise RuntimeError(
        "activity.0004_visibility_backfill found content that is already "
        f"client-facing: comment_published_at={counts['comment_published_at']}, "
        f"comment_published_by={counts['comment_published_by']}, "
        "comment_non_internal_visibility="
        f"{counts['comment_non_internal_visibility']}, "
        f"activity_client_visible={counts['activity_client_visible']}. Phase 5 "
        "publishes nothing, so the schema default was bypassed or content was "
        f"published after activity/0003. Comment samples: {samples or 'none'}. "
        f"Activity samples: {activity_samples or 'none'}. Resolve the rows "
        "before re-running the migration; this migration will not repair them."
    )


class Migration(migrations.Migration):
    dependencies = [("activity", "0003_visibility")]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]

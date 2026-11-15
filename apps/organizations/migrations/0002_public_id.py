from __future__ import annotations

from django.db import migrations, models

from apps.core.identifiers import uuid7


def backfill(apps, schema_editor):
    """Give every existing row its own UUIDv7 without touching anything else."""
    model = apps.get_model("organizations", "Organization")
    manager = model.objects.using(schema_editor.connection.alias)
    batch = []
    for obj in manager.filter(public_id__isnull=True).iterator(chunk_size=500):
        obj.public_id = uuid7()
        batch.append(obj)
        if len(batch) >= 500:
            manager.bulk_update(batch, ["public_id"])
            batch.clear()
    if batch:
        manager.bulk_update(batch, ["public_id"])


class Migration(migrations.Migration):
    dependencies = [("organizations", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="organization",
            name="public_id",
            field=models.UUIDField(default=uuid7, editable=False, null=True),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="organization",
            name="public_id",
            field=models.UUIDField(default=uuid7, editable=False, unique=True),
        ),
    ]

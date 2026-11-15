from __future__ import annotations

import uuid6
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("projects", "0002_public_id"), ("core", "0001_uuid_primary_keys")]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveField(model_name="project", name="public_id"),
                migrations.AlterField(
                    model_name="project",
                    name="id",
                    field=models.UUIDField(
                        default=uuid6.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                migrations.AlterField(
                    model_name="projectmembership",
                    name="id",
                    field=models.UUIDField(
                        default=uuid6.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
            ],
            database_operations=[],
        ),
    ]

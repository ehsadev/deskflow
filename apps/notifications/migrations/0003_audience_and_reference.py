"""Add the inert notification audience and reference schema (plan §7.1).

``audience`` is added with ``default="internal"`` so the NOT NULL column can be
added to a populated table: the default is a placeholder for the schema step, not
a claim about existing rows. Phase 7 decides an audience for every row; Phase 5
adds no audience logic and ``notify()`` keeps writing the default.

``object_type`` + ``object_id`` become the authoritative reference for
authorization, rendering and link derivation, while the pre-existing ``task`` and
``ticket`` foreign keys stay untouched as lifecycle references. Phase 5 writes no
reference at all, so every pre-existing row carries ``object_type=""`` — which is
valid and means "no reference". The vocabulary is deliberately **not** closed
here: a CHECK over values only the Phase 7 backfill can populate would either
reject the existing rows or force a fabricated value into them.

``payload_safe=True`` is the default for new rows only. The Phase 7 data
migration sets it to ``False`` for rows that pre-date this schema, because those
rows carry internal text in ``title``/``body``.
"""

from __future__ import annotations

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0002_telegramlinktoken_whatsappverification_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="audience",
            field=models.CharField(
                choices=[("internal", "Internal"), ("client", "Client")],
                default="internal",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="notification",
            name="object_type",
            field=models.CharField(blank=True, default="", max_length=32),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="notification",
            name="object_id",
            field=models.UUIDField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="notification",
            name="payload_safe",
            field=models.BooleanField(default=True),
        ),
        migrations.AddConstraint(
            model_name="notification",
            constraint=models.CheckConstraint(
                condition=models.Q(audience__in=["internal", "client"]),
                name="notification_audience_valid",
            ),
        ),
    ]

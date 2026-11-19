# Stage C (migration plan §1.3): add the nullable Role.organization FK plus the
# constraints that reference it. The column stays nullable in the final schema,
# because a System Role template has no organization.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0001_initial"),
        ("organizations", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="role",
            name="organization",
            field=models.ForeignKey(
                blank=True,
                help_text=(
                    "NULL marks a System Role template: a definition, never assignable."
                ),
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="roles",
                to="organizations.organization",
            ),
        ),
        migrations.AddConstraint(
            model_name="role",
            constraint=models.UniqueConstraint(
                condition=models.Q(("organization__isnull", False)),
                fields=("organization", "key"),
                name="unique_role_key_per_organization",
            ),
        ),
        migrations.AddConstraint(
            model_name="role",
            constraint=models.UniqueConstraint(
                condition=models.Q(("organization__isnull", True)),
                fields=("key",),
                name="unique_system_role_key",
            ),
        ),
        migrations.AddConstraint(
            model_name="role",
            constraint=models.CheckConstraint(
                condition=models.Q(("is_system", True))
                | models.Q(("organization__isnull", False)),
                name="role_template_is_system",
            ),
        ),
    ]

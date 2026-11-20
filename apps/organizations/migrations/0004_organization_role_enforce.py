"""Stage F (migration plan §5.2): enforce the type/role pairing.

A single column cannot be both required and absent, so `organization_role`
stays nullable: the rule "required for internal, forbidden for external" is a
row-local condition across two columns and therefore a CHECK. Making the column
`NOT NULL` was rejected — it would force an external member to carry a role,
which is the overloading this design removes.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("organizations", "0003_backfill_membership_role"),
        ("access", "0005_provision_organization_roles"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="membership",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    membership_type="external", organization_role__isnull=True
                )
                | models.Q(membership_type="internal", organization_role__isnull=False),
                name="membership_role_matches_type",
            ),
        ),
    ]

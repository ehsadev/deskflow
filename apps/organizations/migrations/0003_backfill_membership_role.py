"""Stage E (migration plan §5.1, §5.2): map every membership to a role instance.

Each legacy string maps to **the organization-owned instance** of the target
key: ``Role.objects.get(organization=<the row's organization>, key=<key>)``,
never a global template (``organization_id IS NULL``). The resolved role's
tenant and ``scope_type`` are asserted, an unknown legacy value fails loudly with
the table, row id and value, and the migration asserts afterwards that no
internal membership is unresolved and that no reference points at a template.

Only historical models are used, every query runs on this migration's own
database alias, and rows are read in bounded chunks.

Also in this migration: unresolved invitations carrying the retired ``owner``
role are revoked, and the invitation CHECK is narrowed to the two offerable
values (AC-16). Reverse restores every ``legacy_role`` from the FK's key but does
**not** un-revoke those invitations: their links were retired deliberately and
resurrecting one would restore the ownership-via-invitation path this phase
removes.
"""

from __future__ import annotations

from django.db import migrations, models
from django.utils import timezone

CHUNK = 500

#: Legacy organization role → organization-owned Role key (migration plan §5.1).
#: The keys happen to equal the legacy values, but the table is explicit so a
#: future divergence cannot silently become an identity mapping.
MEMBERSHIP_ROLE_KEYS: dict[str, str] = {
    "owner": "owner",
    "admin": "admin",
    "member": "member",
}

#: Reverse direction: Role key → legacy string. Equal by construction, and
#: asserted rather than assumed because the reverse migration writes it back.
MEMBERSHIP_LEGACY_VALUES: dict[str, str] = {
    key: value for value, key in MEMBERSHIP_ROLE_KEYS.items()
}


class BackfillError(RuntimeError):
    """A row cannot be mapped, so the migration must stop."""


def _role_instances(Role, alias) -> dict[tuple, object]:
    """Every organization-owned role, keyed by ``(organization_id, key)``.

    Templates are excluded by the ``organization__isnull=False`` filter, so a
    template can never be found and therefore never assigned.
    """
    instances = {}
    for role in (
        Role.objects.using(alias)
        .filter(organization__isnull=False)
        .order_by("pk")
        .iterator(chunk_size=CHUNK)
    ):
        instances[(role.organization_id, role.key)] = role
    return instances


def forwards(apps, schema_editor):
    Membership = apps.get_model("organizations", "Membership")
    Invitation = apps.get_model("organizations", "Invitation")
    Role = apps.get_model("access", "Role")
    alias = schema_editor.connection.alias

    roles = _role_instances(Role, alias)

    mapped = 0
    for membership in (
        Membership.objects.using(alias).order_by("pk").iterator(chunk_size=CHUNK)
    ):
        if membership.organization_role_id is not None:
            # Idempotent re-run: the row is already mapped.
            continue
        key = MEMBERSHIP_ROLE_KEYS.get(membership.legacy_role)
        if key is None:
            raise BackfillError(
                "organizations.Membership "
                f"id={membership.pk} has unknown legacy_role="
                f"{membership.legacy_role!r}; refusing to substitute a default."
            )
        role = roles.get((membership.organization_id, key))
        if role is None:
            raise BackfillError(
                "organizations.Membership "
                f"id={membership.pk} has no organization-owned role "
                f"key={key!r} in organization={membership.organization_id}; "
                "run access/0005_provision_organization_roles first."
            )
        if role.organization_id != membership.organization_id:
            raise BackfillError(
                "organizations.Membership "
                f"id={membership.pk} resolved a role owned by another tenant."
            )
        if role.organization_id is None:
            raise BackfillError(
                "organizations.Membership "
                f"id={membership.pk} resolved a global template."
            )
        if role.scope_type != "organization":
            raise BackfillError(
                "organizations.Membership "
                f"id={membership.pk} resolved a {role.scope_type!r}-scoped role."
            )
        Membership.objects.using(alias).filter(pk=membership.pk).update(
            organization_role_id=role.pk,
            membership_type="internal",
        )
        mapped += 1

    unresolved = (
        Membership.objects.using(alias)
        .filter(membership_type="internal", organization_role__isnull=True)
        .count()
    )
    if unresolved:
        raise BackfillError(
            f"organizations.Membership has {unresolved} internal row(s) with no role."
        )
    template_refs = (
        Membership.objects.using(alias)
        .filter(organization_role__organization__isnull=True)
        .count()
    )
    if template_refs:
        raise BackfillError(
            f"organizations.Membership references {template_refs} template role(s)."
        )
    wrong_tenant = (
        Membership.objects.using(alias)
        .exclude(organization_role__isnull=True)
        .exclude(organization_role__organization_id=models.F("organization_id"))
        .count()
    )
    if wrong_tenant:
        raise BackfillError(
            f"organizations.Membership has {wrong_tenant} cross-tenant role(s)."
        )

    # Ownership was never offerable through an invitation (AC-16); retire any
    # pending one instead of leaving a link that could mint an owner.
    now = timezone.now()
    Invitation.objects.using(alias).filter(
        role="owner", accepted_at__isnull=True, revoked_at__isnull=True
    ).update(revoked_at=now, updated_at=now)


def backwards(apps, schema_editor):
    """Restore the pre-Phase-3 strings, or refuse before changing any row.

    Only a role with a documented legacy value can be expressed by the
    pre-Phase-3 schema. A custom role (including one with a 64-character key)
    and an external membership (which holds no role at all) cannot, so this
    checks every row first and then raises with the affected ids and the remedy.
    Nothing is written before that decision, and no value is truncated or
    substituted: guessing here would either lose the role or grant a legacy
    privilege the custom role never had.
    """
    Membership = apps.get_model("organizations", "Membership")
    alias = schema_editor.connection.alias

    problems: list[str] = []
    roleless = Membership.objects.using(alias).filter(organization_role__isnull=True)
    roleless_count = roleless.count()
    if roleless_count:
        samples = ", ".join(
            str(pk) for pk in roleless.order_by("pk").values_list("pk", flat=True)[:10]
        )
        problems.append(
            f"{roleless_count} row(s) hold no organization role at all (e.g. {samples}); "
            "the pre-Phase-3 schema requires one, so convert those external "
            "memberships back to internal first"
        )

    unsupported = (
        Membership.objects.using(alias)
        .exclude(organization_role__isnull=True)
        .exclude(organization_role__key__in=list(MEMBERSHIP_LEGACY_VALUES))
    )
    unsupported_count = unsupported.count()
    if unsupported_count:
        samples = ", ".join(
            f"id={pk} key={key!r}"
            for pk, key in unsupported.order_by("pk").values_list(
                "pk", "organization_role__key"
            )[:10]
        )
        problems.append(
            f"{unsupported_count} row(s) hold a role with no legacy value "
            f"(e.g. {samples}); reassign them to a seeded organization role first"
        )

    if problems:
        raise BackfillError(
            "Phase 3 cannot be reversed safely: "
            + "; ".join(problems)
            + ". No row was changed."
        )

    rows = (
        Membership.objects.using(alias)
        .filter(organization_role__isnull=False)
        .order_by("pk")
        .values_list("pk", "organization_role__key")
    )
    for membership_id, key in rows.iterator(chunk_size=CHUNK):
        Membership.objects.using(alias).filter(pk=membership_id).update(
            legacy_role=MEMBERSHIP_LEGACY_VALUES[key]
        )


class Migration(migrations.Migration):
    dependencies = [
        ("organizations", "0002_membership_organization_role_expand"),
        ("access", "0005_provision_organization_roles"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
        # AC-16: `owner` is no longer offerable, so the database may not store it
        # on a new invitation either. The forward step above retired the rows
        # that already carried it.
        migrations.RemoveConstraint(
            model_name="invitation",
            name="invitation_role_valid",
        ),
        migrations.AddConstraint(
            model_name="invitation",
            constraint=models.CheckConstraint(
                condition=models.Q(role__in=["member", "admin"]),
                name="invitation_role_valid",
            ),
        ),
        migrations.AlterField(
            model_name="invitation",
            name="role",
            field=models.CharField(
                choices=[("member", "Member"), ("admin", "Administrator")],
                default="member",
                max_length=16,
            ),
        ),
    ]

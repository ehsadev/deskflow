"""Create organization-owned Role instances from the System Role templates.

A template (``organization_id IS NULL``) is a definition and is never
assignable. Every organization owns one instance per template, carrying the
same ``key``, ``scope_type`` and permission rows; only the instance can be
granted, and only inside that organization.

The functions here take the model classes explicitly and import no model, so the
same implementation serves the ``access/0005`` data migration (through
historical model classes, as migrations require) and ``create_organization`` at
runtime — the two paths cannot drift.

Reverse migrations use :func:`role_matches_preset` as their proof of ownership:
only a row that still equals the approved preset is the copy a seed or
provisioning migration wrote. A role a tenant renamed, re-scoped, deactivated or
gave a different permission set is preserved, never deleted, even when its
``key`` matches a seeded one.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

#: Relations owned by the role itself. A role's own permission links die with
#: it and never make it "referenced"; only other tables' references do.
OWNED_RELATIONS = frozenset({"access.RolePermission"})


class RoleInstanceReferenced(RuntimeError):
    """Raised when an organization Role instance may not be removed."""


def related_reference_counts(role: Any) -> dict[str, int]:
    """Count rows in other tables that reference ``role``.

    Walks the role's inbound relations (reverse FKs and reverse one-to-ones).
    Phase 1 adds no such relation other than ``access.RolePermission``, which is
    the role's own content and is excluded, so this returns an empty mapping;
    from Phase 3 the membership role FKs appear here and a referenced instance
    is then never deleted.
    """
    counts: dict[str, int] = {}
    for relation in role._meta.related_objects:
        if not (relation.one_to_many or relation.one_to_one):
            continue
        label = relation.related_model._meta.label
        if label in OWNED_RELATIONS:
            continue
        count = relation.related_model.objects.filter(
            **{relation.field.name: role}
        ).count()
        if count:
            counts[f"{label}.{relation.field.name}"] = count
    return counts


def role_matches_preset(
    *,
    role: Any,
    preset: Any,
    role_permission_model: Any,
) -> bool:
    """Whether ``role`` still carries exactly the preset's definition.

    A mismatch means the row is not exclusively the migration's: either it was
    written by someone else, or a tenant has edited it since. Either way a
    rollback must preserve it, because deleting it would destroy data the
    migration never created or no longer owns.
    """
    if not role.is_system:
        return False
    # Deactivation is a tenant modification: provisioning writes every instance
    # and template active, so an inactive row is no longer the copy the
    # migration wrote and must survive a rollback.
    if not role.is_active:
        return False
    if (
        role.key != preset.key
        or role.name != preset.name
        or role.description != preset.description
        or role.scope_type != preset.scope_type
    ):
        return False
    linked = set(
        role_permission_model.objects.filter(role=role).values_list(
            "permission_id", flat=True
        )
    )
    return linked == set(preset.permission_codes)


def provision_organization_roles(
    *,
    organization: Any,
    role_model: Any,
    role_permission_model: Any,
) -> list[Any]:
    """Give ``organization`` one instance of every System Role template.

    Idempotent on ``(organization, key)``. An instance that already exists is
    left alone apart from missing permission rows being added: a tenant that
    cloned or edited its copy keeps its own permission set, because a later
    preset change must never rewrite an organization's role definition.

    Returns the organization's instances, ordered by template key.
    """
    templates = role_model.objects.filter(
        organization__isnull=True, is_system=True
    ).order_by("key")

    instances: list[Any] = []
    for template in templates:
        instance, _ = role_model.objects.get_or_create(
            organization=organization,
            key=template.key,
            defaults={
                "name": template.name,
                "description": template.description,
                "scope_type": template.scope_type,
                "is_system": True,
                "is_active": True,
            },
        )
        permission_ids: Iterable[Any] = role_permission_model.objects.filter(
            role=template
        ).values_list("permission_id", flat=True)
        for permission_id in permission_ids:
            role_permission_model.objects.get_or_create(
                role=instance, permission_id=permission_id
            )
        instances.append(instance)
    return instances


def _remove_roles_still_matching_presets(
    roles: Iterable[Any],
    *,
    presets_by_key: dict[str, Any],
    role_permission_model: Any,
) -> int:
    """Delete only ``roles`` that still equal their preset; refuse if referenced.

    Everything is checked before the first delete, so a refusal leaves the
    database untouched.
    """
    owned = [
        role
        for role in roles
        if role.key in presets_by_key
        and role_matches_preset(
            role=role,
            preset=presets_by_key[role.key],
            role_permission_model=role_permission_model,
        )
    ]
    referenced = {
        role.pk: counts for role in owned if (counts := related_reference_counts(role))
    }
    if referenced:
        raise RoleInstanceReferenced(
            f"Seeded roles are still referenced elsewhere: {referenced}"
        )
    for role in owned:
        role.delete()
    return len(owned)


def remove_provisioned_role_instances(
    *,
    organization: Any,
    presets: Iterable[Any],
    role_model: Any,
    role_permission_model: Any,
) -> int:
    """Remove the instances provisioning wrote for one organization.

    A role that merely shares a seeded ``key`` — a pre-existing row, or one the
    tenant edited — is preserved. If any instance is referenced by another table
    the whole removal is refused before anything is deleted: a reference is
    never cascaded away.

    Returns the number of instances removed.
    """
    presets_by_key = {preset.key: preset for preset in presets}
    candidates = role_model.objects.filter(
        organization=organization, key__in=list(presets_by_key)
    )
    return _remove_roles_still_matching_presets(
        candidates,
        presets_by_key=presets_by_key,
        role_permission_model=role_permission_model,
    )


def remove_seeded_system_roles(
    *,
    presets: Iterable[Any],
    role_model: Any,
    role_permission_model: Any,
) -> int:
    """Remove the global templates the seed migration wrote, and nothing else.

    A template that no longer equals the preset was not written by the seed (or
    has been changed since), so it is preserved. A referenced template refuses
    the whole removal.

    Returns the number of templates removed.
    """
    presets_by_key = {preset.key: preset for preset in presets}
    candidates = role_model.objects.filter(
        organization__isnull=True, key__in=list(presets_by_key)
    )
    return _remove_roles_still_matching_presets(
        candidates,
        presets_by_key=presets_by_key,
        role_permission_model=role_permission_model,
    )

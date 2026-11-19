"""Create organization-owned Role instances from the System Role templates.

A template (``organization_id IS NULL``) is a definition and is never
assignable. Every organization owns one instance per template, carrying the
same ``key``, ``scope_type`` and permission rows; only the instance can be
granted, and only inside that organization.

The functions here take the model classes explicitly and import no model, so the
same implementation serves the ``access/0005`` data migration (through
historical model classes, as migrations require) and ``create_organization`` at
runtime — the two paths cannot drift.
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


def remove_organization_role_instances(
    *,
    organization: Any,
    keys: Iterable[str],
    role_model: Any,
) -> int:
    """Delete the instances this phase created for one organization.

    Only rows owned by ``organization`` with one of ``keys`` are candidates, so
    templates and unrelated roles are never touched. If any candidate is
    referenced by another table the whole removal is refused before anything is
    deleted — a reference is never cascaded away.
    """
    candidates = list(
        role_model.objects.filter(organization=organization, key__in=list(keys))
    )
    referenced = {
        role.pk: counts
        for role in candidates
        if (counts := related_reference_counts(role))
    }
    if referenced:
        raise RoleInstanceReferenced(
            f"Role instances of organization {organization.pk} are still "
            f"referenced: {referenced}"
        )
    removed = 0
    for role in candidates:
        role.delete()
        removed += 1
    return removed

"""Role, Permission, and RolePermission models (design §5.2–5.4).

Three kinds of :class:`Role` row exist, and exactly one of them is assignable:

===========================  =================  ===========  ==================
Kind                          ``organization``   ``is_system``  Assignable
===========================  =================  ===========  ==================
System Role template         ``NULL``           ``True``     no
Seeded role instance         the tenant         ``True``     inside the tenant
Custom role                  the tenant         ``False``    inside the tenant
===========================  =================  ===========  ==================

``organization_id IS NULL`` is never a wildcard: a template is a definition that
is copied into an organization-owned instance, and only the instance is ever
granted. Nothing in this module grants a capability from ``key``, ``name``,
``is_system``, or a rank — permissions come from :class:`RolePermission` rows.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models

from apps.core.identifiers import uuid7

# Design §5.4 — a role may grant a permission at its own scope or a narrower
# one, never a wider one.
REACH: dict[str, int] = {"organization": 3, "project": 2, "team": 1}


class RoleQuerySet(models.QuerySet["Role"]):
    def templates(self) -> RoleQuerySet:
        """Global System Role templates: definitions, never assignable."""
        return self.filter(organization__isnull=True, is_system=True)

    def usable_in(self, organization: models.Model | None) -> RoleQuerySet:
        """Roles assignable inside ``organization``, or nothing at all.

        Fails closed: a missing organization yields an empty queryset rather
        than every tenant's roles. Templates (``organization_id IS NULL``) never
        match, because the filter compares against a concrete organization, so
        no caller can arrive at "a template belongs to everyone". Roles of
        another organization and deactivated roles are excluded.
        """
        if organization is None or organization.pk is None:
            return self.none()
        return self.filter(organization_id=organization.pk, is_active=True)


class Role(models.Model):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    organization = models.ForeignKey(
        "organizations.Organization",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="roles",
        help_text=(
            "NULL marks a System Role template: a definition, never assignable."
        ),
    )
    key = models.CharField(max_length=64)
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    scope_type = models.CharField(max_length=20)
    is_system = models.BooleanField(
        default=False,
        help_text="Provenance only; never an authorization input on its own.",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = RoleQuerySet.as_manager()

    class Meta:
        ordering = ["organization_id", "key"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "key"],
                condition=models.Q(organization__isnull=False),
                name="unique_role_key_per_organization",
            ),
            models.UniqueConstraint(
                fields=["key"],
                condition=models.Q(organization__isnull=True),
                name="unique_system_role_key",
            ),
            models.CheckConstraint(
                condition=models.Q(is_system=True)
                | models.Q(organization__isnull=False),
                name="role_template_is_system",
            ),
            models.CheckConstraint(
                condition=models.Q(scope_type__in=["organization", "project", "team"]),
                name="role_scope_type_valid",
            ),
        ]

    def __str__(self) -> str:
        owner = self.organization_id if self.organization_id else "template"
        return f"{self.key} ({owner})"

    @property
    def is_template(self) -> bool:
        """A global definition, not a grant."""
        return self.organization_id is None


class Permission(models.Model):
    """One catalog entry. Rows are immutable at runtime (design §5.3)."""

    code = models.CharField(max_length=64, primary_key=True)
    description = models.TextField()
    category = models.CharField(max_length=32)
    scope_type = models.CharField(max_length=20)

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return self.code


class RolePermission(models.Model):
    role = models.ForeignKey(
        Role,
        on_delete=models.CASCADE,
        related_name="permission_links",
    )
    permission = models.ForeignKey(
        Permission,
        on_delete=models.CASCADE,
        related_name="role_links",
    )

    class Meta:
        ordering = ["role_id", "permission_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["role", "permission"],
                name="rolepermission_unique",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.role_id} -> {self.permission_id}"

    def clean(self) -> None:
        """Enforce the cross-table scope-reach rule (design §5.4).

        ``REACH[permission.scope_type] <= REACH[role.scope_type]``. This cannot
        be a database constraint because it spans two tables, so it lives here
        (and, from Phase 3, in the writing services) rather than being claimed
        as something PostgreSQL enforces.
        """
        role_scope = getattr(self.role, "scope_type", None)
        permission_scope = getattr(self.permission, "scope_type", None)
        if role_scope is None or permission_scope is None:
            raise ValidationError(
                "A role and a permission are required to validate reach."
            )
        if role_scope not in REACH:
            raise ValidationError(f"Unknown role scope_type: {role_scope}")
        if permission_scope not in REACH:
            raise ValidationError(f"Unknown permission scope_type: {permission_scope}")
        if REACH[permission_scope] > REACH[role_scope]:
            raise ValidationError(
                f"Permission {self.permission_id} is {permission_scope}-scoped and "
                f"cannot be granted to a {role_scope}-scoped role."
            )

    def save(self, *args, **kwargs) -> None:
        self.full_clean()
        super().save(*args, **kwargs)

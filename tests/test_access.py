"""Phase 1 acceptance tests for the access catalog and Role substrate.

Covers the model constraints, the scope-reach rule, the catalog seed, the eight
System Role templates, organization provisioning, and the staged migration
history. Database-backed classes run on PostgreSQL, as the requirement states.
"""

from __future__ import annotations

from importlib import import_module
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase

from apps.access.catalog import PERMISSION_CODES, PERMISSIONS
from apps.access.models import Permission, Role, RolePermission
from apps.access.presets import SYSTEM_ROLE_KEYS, SYSTEM_ROLE_PRESETS
from apps.access.provisioning import (
    related_reference_counts,
    remove_provisioned_role_instances,
)
from apps.access.services import (
    INACTIVE_ROLE,
    ROLE_MISSING,
    TEMPLATE_NOT_ASSIGNABLE,
    WRONG_ORGANIZATION,
    WRONG_SCOPE,
    RoleAssignmentTransactionRequired,
    resolve_assignable_role,
    usable_role,
)
from apps.access.services import (
    provision_organization_roles as runtime_provision,
)
from apps.organizations.models import Organization
from apps.organizations.services import create_organization

from .factories import make_org, make_user
from .testbase import SerializedRollbackTestCase

# --- Expected presets, transcribed from design §7.1–7.3 ----------------------
# Kept literal on purpose: the assertion must fail if presets.py drifts from the
# approved design, which a shared constant would hide.
EXPECTED_PRESETS: dict[str, tuple[str, tuple[str, ...]]] = {
    "owner": (
        "organization",
        (
            "organization.view",
            "organization.update",
            "organization.view_members",
            "organization.manage_members",
            "organization.manage_roles",
            "organization.transfer_ownership",
            "organization.deactivate",
            "organization.manage_teams",
            "organization.manage_projects",
            "organization.access_all_projects",
            "organization.access_all_teams",
            "project.view",
            "task.view",
            "comment.view",
            "activity.view",
            "team.view",
            "visibility.publish",
            "visibility.unpublish",
        ),
    ),
    "admin": (
        "organization",
        (
            "organization.view",
            "organization.update",
            "organization.view_members",
            "organization.manage_members",
            "organization.manage_roles",
            "organization.manage_teams",
            "organization.manage_projects",
            "organization.access_all_projects",
            "organization.access_all_teams",
            "project.view",
            "task.view",
            "comment.view",
            "activity.view",
            "team.view",
            "visibility.publish",
            "visibility.unpublish",
        ),
    ),
    "member": (
        "organization",
        ("organization.view", "organization.view_members"),
    ),
    "project_lead": (
        "project",
        (
            "project.view",
            "project.view_members",
            "project.update",
            "project.change_status",
            "project.manage_members",
            "project.manage_teams",
            "task.view",
            "task.create",
            "task.update",
            "task.assign",
            "task.change_status",
            "task.change_priority",
            "task.delete",
            "comment.view",
            "comment.create",
            "comment.manage",
            "activity.view",
            "report.view",
        ),
    ),
    "project_contributor": (
        "project",
        (
            "project.view",
            "project.view_members",
            "task.view",
            "task.create",
            "task.update",
            "task.assign",
            "task.change_status",
            "task.change_priority",
            "comment.view",
            "comment.create",
            "activity.view",
            "report.view",
        ),
    ),
    "observer": (
        "project",
        ("project.view", "task.view", "comment.view", "activity.view"),
    ),
    "team_manager": (
        "team",
        ("team.view", "team.update", "team.manage_members"),
    ),
    "team_member": ("team", ("team.view",)),
}

# --- Expected catalog, transcribed from design §6.1–6.3 ----------------------
EXPECTED_CATALOG: dict[str, tuple[str, str]] = {
    # §6.1
    "organization.view": ("organization", "organization"),
    "organization.update": ("organization", "organization"),
    "organization.deactivate": ("organization", "organization"),
    "organization.view_members": ("organization", "organization"),
    "organization.manage_members": ("organization", "organization"),
    "organization.manage_roles": ("organization", "organization"),
    "organization.transfer_ownership": ("organization", "organization"),
    "organization.manage_teams": ("organization", "organization"),
    "organization.manage_projects": ("organization", "organization"),
    "organization.access_all_projects": ("admission", "organization"),
    "organization.access_all_teams": ("admission", "organization"),
    # §6.2
    "project.view": ("project", "project"),
    "project.view_members": ("project", "project"),
    "project.update": ("project", "project"),
    "project.manage_members": ("project", "project"),
    "project.manage_teams": ("project", "project"),
    "project.change_status": ("project", "project"),
    "task.view": ("task", "project"),
    "task.create": ("task", "project"),
    "task.update": ("task", "project"),
    "task.assign": ("task", "project"),
    "task.change_status": ("task", "project"),
    "task.change_priority": ("task", "project"),
    "task.delete": ("task", "project"),
    "comment.view": ("comment", "project"),
    "comment.create": ("comment", "project"),
    "comment.manage": ("comment", "project"),
    "activity.view": ("activity", "project"),
    "report.view": ("report", "project"),
    "report.export": ("report", "project"),
    "visibility.publish": ("visibility", "project"),
    "visibility.unpublish": ("visibility", "project"),
    # §6.3
    "team.view": ("team", "team"),
    "team.update": ("team", "team"),
    "team.manage_members": ("team", "team"),
    "team.delete": ("team", "team"),
}


def template(key: str) -> Role:
    return Role.objects.get(key=key, organization__isnull=True)


def codes_of(role: Role) -> set[str]:
    return set(
        RolePermission.objects.filter(role=role).values_list("permission_id", flat=True)
    )


class CatalogSeedTests(TestCase):
    def test_every_design_code_exists_exactly_once(self):
        rows = list(Permission.objects.values_list("code", flat=True))
        self.assertEqual(len(rows), len(set(rows)))
        self.assertEqual(set(rows), set(EXPECTED_CATALOG))

    def test_catalog_constant_matches_the_design(self):
        self.assertEqual(len(PERMISSIONS), len(set(PERMISSION_CODES)))
        for code, description, category, scope_type in PERMISSIONS:
            self.assertEqual((category, scope_type), EXPECTED_CATALOG[code], code)
            self.assertTrue(description.strip(), code)

    def test_seeded_rows_match_the_catalog_metadata(self):
        for code, (category, scope_type) in EXPECTED_CATALOG.items():
            permission = Permission.objects.get(code=code)
            self.assertEqual(permission.category, category, code)
            self.assertEqual(permission.scope_type, scope_type, code)

    def test_scope_and_category_counts_match_the_design(self):
        self.assertEqual(
            Permission.objects.filter(scope_type="organization").count(),
            len([1 for c, s in EXPECTED_CATALOG.values() if s == "organization"]),
        )
        self.assertEqual(
            Permission.objects.filter(scope_type="project").count(),
            len([1 for c, s in EXPECTED_CATALOG.values() if s == "project"]),
        )
        self.assertEqual(
            Permission.objects.filter(scope_type="team").count(),
            len([1 for c, s in EXPECTED_CATALOG.values() if s == "team"]),
        )

    def test_report_export_exists_but_is_granted_to_no_preset(self):
        self.assertTrue(Permission.objects.filter(code="report.export").exists())
        granted = set(
            RolePermission.objects.filter(permission_id="report.export").values_list(
                "role__key", flat=True
            )
        )
        self.assertEqual(granted, set())

    def test_report_export_is_not_wired_to_any_surface(self):
        """No view, form, serializer, template or API mentions the code."""
        from pathlib import Path

        from django.conf import settings

        base = Path(settings.BASE_DIR)
        searchable = []
        for root in (base / "apps", base / "templates", base / "static"):
            if not root.exists():
                continue
            searchable.extend(
                path
                for path in root.rglob("*")
                if path.is_file()
                and path.suffix in {".py", ".html", ".js"}
                and "apps/access" not in path.as_posix()
            )
        offenders = [
            path.as_posix()
            for path in searchable
            if "report.export" in path.read_text(encoding="utf-8", errors="ignore")
        ]
        self.assertEqual(offenders, [])


class RoleConstraintTests(TestCase):
    def setUp(self):
        self.owner = make_user("constraints@example.com")
        self.organization = make_org("Constraints", self.owner)

    def test_valid_scope_types_are_accepted(self):
        for index, scope in enumerate(["organization", "project", "team"]):
            Role.objects.create(
                organization=self.organization,
                key=f"custom-{index}",
                name=f"Custom {index}",
                scope_type=scope,
                is_system=False,
            )
        self.assertEqual(
            Role.objects.filter(organization=self.organization).count(), 11
        )

    def test_invalid_scope_type_is_rejected_by_the_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Role.objects.create(
                organization=self.organization,
                key="custom-bad",
                name="Bad",
                scope_type="galaxy",
                is_system=False,
            )

    def test_role_key_is_unique_per_organization(self):
        Role.objects.create(
            organization=self.organization,
            key="dup",
            name="One",
            scope_type="team",
            is_system=False,
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            Role.objects.create(
                organization=self.organization,
                key="dup",
                name="Two",
                scope_type="team",
                is_system=False,
            )

    def test_role_key_may_repeat_across_organizations(self):
        other = make_org("Other", make_user("other-constraints@example.com"))
        Role.objects.create(
            organization=self.organization,
            key="shared",
            name="One",
            scope_type="team",
            is_system=False,
        )
        Role.objects.create(
            organization=other,
            key="shared",
            name="Two",
            scope_type="team",
            is_system=False,
        )
        self.assertEqual(Role.objects.filter(key="shared").count(), 2)

    def test_a_global_role_must_be_a_system_role(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Role.objects.create(
                organization=None,
                key="global-custom",
                name="Global custom",
                scope_type="organization",
                is_system=False,
            )

    def test_rolepermission_pair_is_unique(self):
        role = template("member")
        with self.assertRaises(IntegrityError), transaction.atomic():
            RolePermission.objects.bulk_create(
                [
                    RolePermission(role=role, permission_id="organization.view"),
                    RolePermission(role=role, permission_id="organization.view"),
                ]
            )


class RolePermissionReachTests(TestCase):
    def setUp(self):
        self.owner = make_user("reach@example.com")
        self.organization = make_org("Reach", self.owner)

    def _pair(self, role_scope: str, code: str) -> RolePermission:
        role = Role.objects.create(
            organization=self.organization,
            key=f"reach-{role_scope}-{code.replace('.', '-')}",
            name="Reach probe",
            scope_type=role_scope,
            is_system=False,
        )
        return RolePermission(role=role, permission_id=code)

    def test_a_project_role_cannot_hold_an_organization_permission(self):
        link = self._pair("project", "organization.manage_members")
        with self.assertRaises(ValidationError):
            link.clean()

    def test_a_team_role_cannot_hold_a_project_permission(self):
        link = self._pair("team", "project.view")
        with self.assertRaises(ValidationError):
            link.clean()

    def test_a_team_role_cannot_hold_an_organization_permission(self):
        link = self._pair("team", "organization.view")
        with self.assertRaises(ValidationError):
            link.clean()

    def test_an_organization_role_may_hold_a_task_permission(self):
        self._pair("organization", "task.view").clean()

    def test_a_project_role_may_hold_a_project_permission(self):
        self._pair("project", "task.assign").clean()

    def test_save_refuses_an_invalid_reach_instead_of_only_clean(self):
        link = self._pair("team", "task.view")
        with self.assertRaises(ValidationError):
            link.save()
        self.assertFalse(
            RolePermission.objects.filter(
                role=link.role, permission_id="task.view"
            ).exists()
        )


class UsableInTests(TestCase):
    def setUp(self):
        self.owner_a = make_user("usable-a@example.com")
        self.owner_b = make_user("usable-b@example.com")
        self.org_a = make_org("Usable A", self.owner_a)
        self.org_b = make_org("Usable B", self.owner_b)

    def test_role_of_organization_a_is_not_usable_in_organization_b(self):
        role = Role.objects.get(organization=self.org_a, key="owner")
        self.assertNotIn(role, Role.objects.usable_in(self.org_b))
        self.assertIn(role, Role.objects.usable_in(self.org_a))

    def test_templates_are_never_usable(self):
        self.assertEqual(Role.objects.filter(organization__isnull=True).count(), 8)
        for organization in (self.org_a, self.org_b):
            self.assertFalse(
                Role.objects.usable_in(organization)
                .filter(organization__isnull=True)
                .exists()
            )
        self.assertFalse(
            set(Role.objects.usable_in(self.org_a)).intersection(
                set(Role.objects.templates())
            )
        )

    def test_usable_in_fails_closed_without_an_organization(self):
        self.assertEqual(list(Role.objects.usable_in(None)), [])

    def test_inactive_roles_are_excluded(self):
        role = Role.objects.get(organization=self.org_a, key="team_member")
        role.is_active = False
        role.save(update_fields=["is_active", "updated_at"])
        self.assertNotIn(role, Role.objects.usable_in(self.org_a))

    def test_usable_in_returns_only_that_organizations_roles(self):
        self.assertEqual(
            set(
                Role.objects.usable_in(self.org_a).values_list(
                    "organization_id", flat=True
                )
            ),
            {self.org_a.pk},
        )
        self.assertEqual(Role.objects.usable_in(self.org_a).count(), 8)


class RoleAssignabilityTests(TestCase):
    """Design §5.2/§5.4 — one predicate, five ordered checks, fail closed."""

    def setUp(self):
        self.owner = make_user("assign-owner@example.com")
        self.other_owner = make_user("assign-other@example.com")
        self.organization = make_org("Assignable", self.owner)
        self.other_organization = make_org("Foreign", self.other_owner)

    def instance(self, key: str) -> Role:
        return Role.objects.get(organization=self.organization, key=key)

    def resolve(self, role, *, organization, scope_type):
        """Call the write form inside the caller-owned transaction it requires."""
        with transaction.atomic():
            return resolve_assignable_role(
                role, organization=organization, scope_type=scope_type
            )

    def assert_rejected(self, role, *, organization, scope_type, code):
        """The write form raises with ``code``; the read form returns False."""
        with self.assertRaises(ValidationError) as caught:
            self.resolve(role, organization=organization, scope_type=scope_type)
        self.assertEqual(caught.exception.error_list[0].code, code)
        self.assertFalse(
            usable_role(role, organization=organization, scope_type=scope_type)
        )

    def test_seeded_instance_is_assignable_at_its_own_scope(self):
        for key, scope in (
            ("owner", "organization"),
            ("member", "organization"),
            ("project_lead", "project"),
            ("team_member", "team"),
        ):
            role = self.instance(key)
            resolved = self.resolve(
                role, organization=self.organization, scope_type=scope
            )
            self.assertEqual(resolved.pk, role.pk)
            self.assertTrue(
                usable_role(role, organization=self.organization, scope_type=scope)
            )

    def test_a_custom_role_of_the_same_tenant_is_assignable(self):
        custom = Role.objects.create(
            organization=self.organization,
            key="release_manager",
            name="Release manager",
            scope_type="project",
            is_system=False,
        )
        self.assertEqual(
            self.resolve(
                custom, organization=self.organization, scope_type="project"
            ).pk,
            custom.pk,
        )

    def test_a_role_id_is_accepted(self):
        role = self.instance("observer")
        for value in (role.pk, str(role.pk)):
            self.assertEqual(
                self.resolve(
                    value, organization=self.organization, scope_type="project"
                ).pk,
                role.pk,
            )

    def test_identity_and_permission_rows_are_not_authority(self):
        # A custom role with a seeded-looking key grants nothing it lacks, and
        # the predicate must not read key, name, is_system or a rank.
        custom = Role.objects.create(
            organization=self.organization,
            key="owner_clone",
            name="Owner",
            scope_type="organization",
            is_system=False,
        )
        self.assertFalse(RolePermission.objects.filter(role=custom).exists())
        self.assertTrue(
            usable_role(
                custom, organization=self.organization, scope_type="organization"
            )
        )
        # An instance with every permission removed is still a valid assignment
        # target: assignability is not a permission question.
        stripped = self.instance("admin")
        RolePermission.objects.filter(role=stripped).delete()
        self.assertTrue(
            usable_role(
                stripped, organization=self.organization, scope_type="organization"
            )
        )

    def test_missing_role_is_rejected(self):
        unsaved = Role(key="unsaved", name="Unsaved", scope_type="organization")
        for value in (None, "", "   ", uuid4(), "not-a-uuid", unsaved):
            self.assert_rejected(
                value,
                organization=self.organization,
                scope_type="organization",
                code=ROLE_MISSING,
            )

    def test_a_global_template_is_rejected_for_every_scope(self):
        for key in SYSTEM_ROLE_KEYS:
            role = template(key)
            for scope in ("organization", "project", "team"):
                self.assert_rejected(
                    role,
                    organization=self.organization,
                    scope_type=scope,
                    code=TEMPLATE_NOT_ASSIGNABLE,
                )

    def test_a_template_is_rejected_before_any_tenant_comparison(self):
        self.assert_rejected(
            template("owner"),
            organization=None,
            scope_type="organization",
            code=TEMPLATE_NOT_ASSIGNABLE,
        )
        self.assert_rejected(
            template("team_member"),
            organization=self.other_organization,
            scope_type="banana",
            code=TEMPLATE_NOT_ASSIGNABLE,
        )

    def test_a_foreign_tenant_role_is_rejected(self):
        foreign = Role.objects.get(
            organization=self.other_organization, key="project_lead"
        )
        self.assert_rejected(
            foreign,
            organization=self.organization,
            scope_type="project",
            code=WRONG_ORGANIZATION,
        )
        self.assert_rejected(
            self.instance("owner"),
            organization=None,
            scope_type="organization",
            code=WRONG_ORGANIZATION,
        )
        self.assert_rejected(
            self.instance("owner"),
            organization=Organization(name="Unsaved"),
            scope_type="organization",
            code=WRONG_ORGANIZATION,
        )

    def test_a_role_of_the_wrong_scope_is_rejected(self):
        for key, scope in (
            ("owner", "project"),
            ("owner", "team"),
            ("project_lead", "organization"),
            ("project_lead", "team"),
            ("team_manager", "organization"),
            ("team_manager", "project"),
        ):
            self.assert_rejected(
                self.instance(key),
                organization=self.organization,
                scope_type=scope,
                code=WRONG_SCOPE,
            )
        self.assert_rejected(
            self.instance("owner"),
            organization=self.organization,
            scope_type="banana",
            code=WRONG_SCOPE,
        )

    def test_a_deactivated_role_is_rejected(self):
        role = self.instance("project_contributor")
        Role.objects.filter(pk=role.pk).update(is_active=False)
        self.assert_rejected(
            role,
            organization=self.organization,
            scope_type="project",
            code=INACTIVE_ROLE,
        )

    def test_the_read_form_rereads_the_row_and_never_raises(self):
        role = self.instance("observer")
        Role.objects.filter(pk=role.pk).update(is_active=False)
        self.assertTrue(role.is_active)  # the in-memory row is stale
        self.assertFalse(
            usable_role(role, organization=self.organization, scope_type="project")
        )

    def test_the_read_form_fails_closed(self):
        for value in (None, "", "   ", uuid4(), "garbage"):
            self.assertFalse(
                usable_role(
                    value, organization=self.organization, scope_type="organization"
                )
            )
        self.assertFalse(
            usable_role(
                self.instance("owner"), organization=None, scope_type="organization"
            )
        )


class RoleAssignmentLockingTests(SerializedRollbackTestCase):
    """Design §5.2: the write form locks its row inside a caller transaction.

    ``TransactionTestCase`` is required here: ``TestCase`` wraps every test in an
    atomic block, which would hide the autocommit refusal this class proves.
    """

    serialized_rollback = True

    def setUp(self):
        self.owner = make_user("locking-owner@example.com")
        self.organization = make_org("Locking", self.owner)

    def role(self, key: str = "owner") -> Role:
        return Role.objects.get(organization=self.organization, key=key)

    def test_the_write_form_refuses_autocommit(self):
        self.assertFalse(connection.in_atomic_block)
        with self.assertRaises(RoleAssignmentTransactionRequired):
            resolve_assignable_role(
                self.role(), organization=self.organization, scope_type="organization"
            )

    def test_the_transaction_guard_precedes_argument_validation(self):
        # A misplaced call is a caller defect, never reported as role_missing.
        with self.assertRaises(RoleAssignmentTransactionRequired):
            resolve_assignable_role(
                None, organization=self.organization, scope_type="organization"
            )

    def test_the_write_form_works_inside_a_caller_transaction(self):
        role = self.role()
        with transaction.atomic():
            self.assertTrue(connection.in_atomic_block)
            resolved = resolve_assignable_role(
                role, organization=self.organization, scope_type="organization"
            )
            # The lock is still held here, where the caller writes the assignment.
            self.assertTrue(connection.in_atomic_block)
            self.assertEqual(resolved.pk, role.pk)

    def test_a_stale_role_is_reread_under_the_lock(self):
        role = self.role("project_lead")
        Role.objects.filter(pk=role.pk).update(is_active=False)
        self.assertTrue(role.is_active)  # the in-memory row is stale
        with self.assertRaises(ValidationError) as caught, transaction.atomic():
            resolve_assignable_role(
                role, organization=self.organization, scope_type="project"
            )
        self.assertEqual(caught.exception.error_list[0].code, INACTIVE_ROLE)

    def test_the_read_form_is_lock_free_outside_a_transaction(self):
        role = self.role("observer")
        self.assertFalse(connection.in_atomic_block)
        self.assertTrue(
            usable_role(role, organization=self.organization, scope_type="project")
        )
        Role.objects.filter(pk=role.pk).update(is_active=False)
        self.assertFalse(
            usable_role(role, organization=self.organization, scope_type="project")
        )


class SystemRoleTemplateTests(TestCase):
    def test_exactly_eight_templates_exist(self):
        self.assertEqual(Role.objects.templates().count(), 8)

    def test_template_key_and_scope_pairs_match_the_plan(self):
        pairs = {
            role.key: role.scope_type
            for role in Role.objects.templates().order_by("key")
        }
        self.assertEqual(
            pairs, {key: scope for key, (scope, _) in EXPECTED_PRESETS.items()}
        )
        self.assertEqual(set(SYSTEM_ROLE_KEYS), set(EXPECTED_PRESETS))

    def test_templates_are_global_system_roles(self):
        for role in Role.objects.templates():
            self.assertIsNone(role.organization_id)
            self.assertTrue(role.is_system)
            self.assertTrue(role.is_active)

    def test_template_permission_sets_match_the_design(self):
        for key, (_, permission_codes) in EXPECTED_PRESETS.items():
            self.assertEqual(codes_of(template(key)), set(permission_codes), key)

    def test_member_holds_only_organization_view_and_view_members(self):
        self.assertEqual(
            codes_of(template("member")),
            {"organization.view", "organization.view_members"},
        )
        member_codes = codes_of(template("member"))
        self.assertFalse(
            {c for c in member_codes if c.startswith(("project.", "team.", "task."))}
        )
        self.assertFalse(
            {c for c in member_codes if c.startswith("organization.access_all_")}
        )

    def test_observer_holds_exactly_the_four_view_permissions(self):
        self.assertEqual(
            codes_of(template("observer")),
            {"project.view", "task.view", "comment.view", "activity.view"},
        )
        self.assertNotIn("project.view_members", codes_of(template("observer")))

    def test_no_project_preset_may_publish(self):
        for key in ("project_lead", "project_contributor", "observer"):
            granted = codes_of(template(key))
            self.assertNotIn("visibility.publish", granted, key)
            self.assertNotIn("visibility.unpublish", granted, key)

    def test_owner_and_admin_hold_the_administrative_and_publishing_rows(self):
        for key in ("owner", "admin"):
            granted = codes_of(template(key))
            for code in (
                "organization.manage_members",
                "organization.manage_roles",
                "organization.access_all_projects",
                "organization.access_all_teams",
                "visibility.publish",
                "visibility.unpublish",
            ):
                self.assertIn(code, granted, f"{key}:{code}")

    def test_ownership_transfer_and_deactivation_are_owner_only(self):
        self.assertIn("organization.transfer_ownership", codes_of(template("owner")))
        self.assertIn("organization.deactivate", codes_of(template("owner")))
        for key in ("admin", "member"):
            self.assertNotIn(
                "organization.transfer_ownership", codes_of(template(key)), key
            )
            self.assertNotIn("organization.deactivate", codes_of(template(key)), key)

    def test_team_roles_hold_no_project_or_task_permission(self):
        for key in ("team_manager", "team_member"):
            for code in codes_of(template(key)):
                self.assertTrue(code.startswith("team."), f"{key}:{code}")

    def test_no_permission_is_granted_by_role_metadata(self):
        """Only RolePermission rows grant; is_system/key/name never do."""
        no_links = Role.objects.create(
            organization=None,
            key="owner_copy_of_owner",
            name="Owner",
            scope_type="organization",
            is_system=True,
        )
        self.assertEqual(codes_of(no_links), set())


class OrganizationProvisioningTests(TestCase):
    def setUp(self):
        self.owner = make_user("provision@example.com")
        self.organization = make_org("Provisioned", self.owner)

    def test_every_organization_gets_exactly_eight_owned_instances(self):
        instances = Role.objects.filter(organization=self.organization)
        self.assertEqual(instances.count(), 8)
        self.assertEqual(
            set(instances.values_list("key", flat=True)), set(SYSTEM_ROLE_KEYS)
        )
        self.assertTrue(all(role.is_system for role in instances))

    def test_each_instance_has_the_organization_fk(self):
        for role in Role.objects.filter(organization=self.organization):
            self.assertEqual(role.organization_id, self.organization.pk)

    def test_instances_copy_their_template_permission_codes(self):
        for key in SYSTEM_ROLE_KEYS:
            instance = Role.objects.get(organization=self.organization, key=key)
            self.assertEqual(codes_of(instance), codes_of(template(key)), key)

    def test_instances_are_independent_of_the_template(self):
        instance = Role.objects.get(organization=self.organization, key="owner")
        RolePermission.objects.filter(
            role=template("owner"), permission_id="task.view"
        ).delete()
        self.assertNotEqual(codes_of(instance), codes_of(template("owner")))

    def test_no_membership_like_row_references_a_template(self):
        """No Role FK exists yet, so the inventory is the model relation list."""
        related_models = {
            relation.related_model._meta.label_lower
            for relation in Role._meta.related_objects
            if (relation.many_to_one or relation.one_to_one)
        }
        self.assertEqual(related_models, set())

    def test_provisioning_is_idempotent(self):
        before = (
            Role.objects.filter(organization=self.organization).count(),
            RolePermission.objects.filter(role__organization=self.organization).count(),
        )
        runtime_provision(organization=self.organization)
        runtime_provision(organization=self.organization)
        after = (
            Role.objects.filter(organization=self.organization).count(),
            RolePermission.objects.filter(role__organization=self.organization).count(),
        )
        self.assertEqual(before, after)

    def test_create_organization_provisions_all_eight_instances(self):
        from .factories import make_org as factory_make_org

        fresh = factory_make_org("Freshly created", self.owner)
        self.assertEqual(Role.objects.filter(organization=fresh).count(), 8)
        self.assertEqual(
            set(Role.objects.filter(organization=fresh).values_list("key", flat=True)),
            set(SYSTEM_ROLE_KEYS),
        )

    def test_a_forced_provisioning_failure_rolls_back_organization_creation(self):
        from unittest.mock import patch

        from apps.organizations import services as organization_services

        owner = make_user("rollback@example.com")
        organizations_before = Organization.objects.count()
        roles_before = Role.objects.count()
        links_before = RolePermission.objects.count()

        with (
            patch.object(
                organization_services,
                "provision_organization_roles",
                side_effect=RuntimeError("provisioning failed"),
            ),
            self.assertRaises(RuntimeError),
        ):
            create_organization(name="Rolled back", description="", owner=owner)

        self.assertFalse(Organization.objects.filter(name="Rolled back").exists())
        self.assertEqual(Organization.objects.count(), organizations_before)
        self.assertEqual(Role.objects.count(), roles_before)
        self.assertEqual(RolePermission.objects.count(), links_before)

    def test_reverse_provisioning_removes_only_this_organizations_instances(self):
        from apps.access.provisioning import provision_organization_roles

        other_owner = make_user("provision-other@example.com")
        other = make_org("Untouched", other_owner)
        # An organization with no membership: from Phase 3 a role referenced by
        # a membership is protected, so the removable set is one nobody holds.
        empty = Organization.objects.create(name="No members")
        provision_organization_roles(
            organization=empty,
            role_model=Role,
            role_permission_model=RolePermission,
        )
        removed = remove_provisioned_role_instances(
            organization=empty,
            presets=SYSTEM_ROLE_PRESETS,
            role_model=Role,
            role_permission_model=RolePermission,
        )
        self.assertEqual(removed, 8)
        self.assertFalse(Role.objects.filter(organization=empty).exists())
        self.assertEqual(Role.objects.filter(organization=other).count(), 8)
        self.assertEqual(Role.objects.filter(organization=self.organization).count(), 8)
        self.assertEqual(Role.objects.templates().count(), 8)

    def test_reverse_provisioning_refuses_a_role_a_membership_holds(self):
        """Phase 3: the membership FK is PROTECT, so the reverse refuses."""
        from apps.access import provisioning

        with self.assertRaises(provisioning.RoleInstanceReferenced):
            remove_provisioned_role_instances(
                organization=self.organization,
                presets=SYSTEM_ROLE_PRESETS,
                role_model=Role,
                role_permission_model=RolePermission,
            )
        # Nothing was deleted: the check runs before the first delete.
        self.assertEqual(Role.objects.filter(organization=self.organization).count(), 8)

    def test_a_roles_own_permission_links_do_not_count_as_references(self):
        """Only other tables' references count; the role's own links never do.

        From Phase 3 the organization membership is such a reference, so the
        role is no longer removable — the count is exactly the membership, with
        no ``access.RolePermission`` entry in it.
        """
        role = Role.objects.get(organization=self.organization, key="owner")
        self.assertGreater(RolePermission.objects.filter(role=role).count(), 0)
        self.assertEqual(
            related_reference_counts(role),
            {"organizations.Membership.organization_role": 1},
        )

    def test_reverse_provisioning_fails_safely_when_an_instance_is_referenced(self):
        from unittest.mock import patch

        from apps.access import provisioning

        with (
            patch.object(
                provisioning,
                "related_reference_counts",
                return_value={"membership.organization_role": 1},
            ),
            self.assertRaises(provisioning.RoleInstanceReferenced),
        ):
            remove_provisioned_role_instances(
                organization=self.organization,
                presets=SYSTEM_ROLE_PRESETS,
                role_model=Role,
                role_permission_model=RolePermission,
            )
        # Nothing was deleted because the check runs before the first delete.
        self.assertEqual(Role.objects.filter(organization=self.organization).count(), 8)

    def test_deleting_an_instance_also_removes_its_permission_links(self):
        role = Role.objects.get(organization=self.organization, key="observer")
        role.delete()
        self.assertFalse(Role.objects.filter(pk=role.pk).exists())
        self.assertFalse(RolePermission.objects.filter(role_id=role.pk).exists())


class MigrationGraphTests(TestCase):
    def setUp(self):
        self.loader = MigrationLoader(connection)

    def test_graph_is_acyclic(self):
        self.loader.build_graph()
        for node in self.loader.graph.node_map:
            self.loader.graph.forwards_plan(node)

    def test_access_migrations_apply_in_stage_order(self):
        plan = self.loader.graph.forwards_plan(
            ("access", "0005_provision_organization_roles")
        )
        access_order = [name for app, name in plan if app == "access"]
        self.assertEqual(
            access_order,
            [
                "0001_initial",
                "0002_role_organization",
                "0003_seed_permissions",
                "0004_seed_system_roles",
                "0005_provision_organization_roles",
            ],
        )

    def test_stage_a_has_no_organization_fk(self):
        state = self.loader.project_state(("access", "0001_initial"))
        fields = state.models[("access", "role")].fields
        self.assertNotIn("organization", fields)

    def test_stage_c_adds_the_nullable_fk_and_constraints(self):
        state = self.loader.project_state(("access", "0002_role_organization"))
        role = state.models[("access", "role")]
        organization = role.fields["organization"]
        self.assertTrue(organization.null)
        self.assertEqual(
            str(organization.remote_field.model).lower(), "organizations.organization"
        )
        self.assertEqual(organization.remote_field.on_delete.__name__, "PROTECT")

        names = {constraint.name for constraint in role.options["constraints"]}
        self.assertEqual(
            names,
            {
                "role_scope_type_valid",
                "unique_role_key_per_organization",
                "unique_system_role_key",
                "role_template_is_system",
            },
        )

    def test_stage_a_has_only_the_two_local_constraints(self):
        state = self.loader.project_state(("access", "0001_initial"))
        names = {
            constraint.name
            for constraint in state.models[("access", "role")].options["constraints"]
        }
        self.assertEqual(names, {"role_scope_type_valid"})
        link_names = {
            constraint.name
            for constraint in state.models[("access", "rolepermission")].options[
                "constraints"
            ]
        }
        self.assertEqual(link_names, {"rolepermission_unique"})

    def test_dependencies_pull_the_other_app_in_only_from_stage_c(self):
        stage_a = self.loader.disk_migrations[("access", "0001_initial")]
        self.assertEqual({app for app, _ in stage_a.dependencies}, {"accounts"})
        stage_c = self.loader.disk_migrations[("access", "0002_role_organization")]
        self.assertIn(("organizations", "0001_initial"), stage_c.dependencies)


class MigrationBehaviourTests(SerializedRollbackTestCase):
    """Runs the access migrations forwards and backwards on PostgreSQL.

    The schema is restored to the newest graph in ``tearDown`` so the rest of
    the suite never observes a partially migrated database. ``serialized_rollback``
    restores the seeded catalog after the flush that follows a transaction test.
    """

    serialized_rollback = True

    def tearDown(self):
        self._migrate_to_leaves()

    # -- helpers ------------------------------------------------------------
    def _migrate_to(self, node):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([node])

    def _migrate_to_leaves(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def _unwind_phase3(self):
        """Reverse the Phase 3 migrations that reference ``access.Role`` first.

        Phase 3 makes ``migrate access …`` impossible on its own: the membership
        and assignment FKs are ``PROTECT``, so the documented rollback order
        (migration plan §5.9) is organizations/projects/teams back to their
        pre-Phase-3 state, then access. This helper is what those tests use.
        """
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(
            [
                ("teams", "0001_initial"),
                ("projects", "0001_initial"),
                ("organizations", "0001_initial"),
            ]
        )

    def _provisioned_organization(self, name):
        """An organization with its role instances and **no membership**.

        Phase 3 protects every role a membership holds, and removal is
        all-or-nothing for the organization, so an organization created through
        ``create_organization`` can never have its instances removed. These
        reverse-provisioning tests use a tenant with no members on purpose.
        """
        from apps.access.provisioning import provision_organization_roles

        organization = Organization.objects.create(name=name)
        provision_organization_roles(
            organization=organization,
            role_model=Role,
            role_permission_model=RolePermission,
        )
        return organization

    def _historical(self, node):
        loader = MigrationLoader(connection)
        return loader.project_state(node).apps

    def _applied(self):
        return set(MigrationLoader(connection).applied_migrations)

    # -- seeds --------------------------------------------------------------
    def test_seed_permissions_is_idempotent(self):
        self._migrate_to(("access", "0004_seed_system_roles"))
        state = ("access", "0004_seed_system_roles")
        historical = self._historical(state)
        Permission = historical.get_model("access", "Permission")
        before = Permission.objects.count()
        seed = import_module("apps.access.migrations.0003_seed_permissions")
        seed.seed_permissions(historical, None)
        seed.seed_permissions(historical, None)
        self.assertEqual(Permission.objects.count(), before)
        self.assertEqual(before, len(PERMISSIONS))

    def test_seed_system_roles_is_idempotent(self):
        self._migrate_to(("access", "0004_seed_system_roles"))
        state = ("access", "0004_seed_system_roles")
        historical = self._historical(state)
        Role = historical.get_model("access", "Role")
        RolePermission = historical.get_model("access", "RolePermission")
        before = (Role.objects.count(), RolePermission.objects.count())
        seed = import_module("apps.access.migrations.0004_seed_system_roles")
        seed.seed_system_roles(historical, None)
        seed.seed_system_roles(historical, None)
        self.assertEqual((Role.objects.count(), RolePermission.objects.count()), before)
        self.assertEqual(before[0], 8)

    def test_reverse_permission_seed_keeps_unrelated_rows(self):
        self._migrate_to(("access", "0004_seed_system_roles"))
        state = ("access", "0004_seed_system_roles")
        historical = self._historical(state)
        Permission = historical.get_model("access", "Permission")
        roles = import_module("apps.access.migrations.0004_seed_system_roles")
        # Reverse order: the templates and their links go before the catalog.
        roles.unseed_system_roles(historical, None)
        Permission.objects.create(
            code="custom.unrelated",
            description="Not part of the catalog",
            category="custom",
            scope_type="team",
        )
        seed = import_module("apps.access.migrations.0003_seed_permissions")
        seed.unseed_permissions(historical, None)
        self.assertTrue(Permission.objects.filter(code="custom.unrelated").exists())
        self.assertEqual(Permission.objects.count(), 1)

    def test_reverse_permission_seed_preserves_linked_catalog_rows(self):
        """Reversing the catalog alone must never cascade tenant links away."""
        self._migrate_to(("access", "0004_seed_system_roles"))
        state = ("access", "0004_seed_system_roles")
        historical = self._historical(state)
        Permission = historical.get_model("access", "Permission")
        RolePermission = historical.get_model("access", "RolePermission")
        links_before = RolePermission.objects.count()
        linked_codes = set(
            RolePermission.objects.values_list("permission_id", flat=True)
        )
        self.assertGreater(links_before, 0)
        # Two catalog codes are held by no preset, so they are not linked.
        self.assertLess(len(linked_codes), len(PERMISSIONS))

        seed = import_module("apps.access.migrations.0003_seed_permissions")
        seed.unseed_permissions(historical, None)

        # Every linked catalog row survives, and not one link was cascaded.
        self.assertEqual(
            set(Permission.objects.values_list("code", flat=True)), linked_codes
        )
        self.assertEqual(RolePermission.objects.count(), links_before)

    def test_reverse_permission_seed_preserves_a_redefined_catalog_code(self):
        self._migrate_to(("access", "0004_seed_system_roles"))
        state = ("access", "0004_seed_system_roles")
        historical = self._historical(state)
        Permission = historical.get_model("access", "Permission")
        roles = import_module("apps.access.migrations.0004_seed_system_roles")
        roles.unseed_system_roles(historical, None)
        Permission.objects.filter(code="team.view").update(
            description="Locally redefined"
        )
        seed = import_module("apps.access.migrations.0003_seed_permissions")
        seed.unseed_permissions(historical, None)
        self.assertEqual(
            set(Permission.objects.values_list("code", flat=True)), {"team.view"}
        )

    def test_reverse_system_roles_keeps_unrelated_roles(self):
        self._migrate_to(("access", "0004_seed_system_roles"))
        state = ("access", "0004_seed_system_roles")
        historical = self._historical(state)
        Role = historical.get_model("access", "Role")
        Role.objects.create(
            organization=None,
            key="custom_template",
            name="Custom template",
            scope_type="team",
            is_system=True,
        )
        seed = import_module("apps.access.migrations.0004_seed_system_roles")
        seed.unseed_system_roles(historical, None)
        self.assertEqual(
            set(Role.objects.values_list("key", flat=True)), {"custom_template"}
        )

    def test_seed_system_roles_does_not_overwrite_a_preexisting_template(self):
        self._migrate_to(("access", "0003_seed_permissions"))
        state = ("access", "0003_seed_permissions")
        historical = self._historical(state)
        Role = historical.get_model("access", "Role")
        RolePermission = historical.get_model("access", "RolePermission")

        preexisting = Role.objects.create(
            organization=None,
            key="owner",
            name="Tenant-owned definition",
            description="Not the preset",
            scope_type="organization",
            is_system=True,
        )
        RolePermission.objects.create(
            role=preexisting, permission_id="organization.view"
        )

        seed = import_module("apps.access.migrations.0004_seed_system_roles")
        seed.seed_system_roles(historical, None)

        kept = Role.objects.get(pk=preexisting.pk)
        self.assertEqual(kept.name, "Tenant-owned definition")
        self.assertEqual(
            set(
                RolePermission.objects.filter(role=kept).values_list(
                    "permission_id", flat=True
                )
            ),
            {"organization.view"},
        )
        # The seven it did create carry the full preset definition.
        self.assertEqual(Role.objects.filter(organization__isnull=True).count(), 8)
        observer = Role.objects.get(key="observer", organization__isnull=True)
        self.assertEqual(observer.name, "Observer")
        self.assertEqual(
            set(
                RolePermission.objects.filter(role=observer).values_list(
                    "permission_id", flat=True
                )
            ),
            set(EXPECTED_PRESETS["observer"][1]),
        )

    def test_reverse_system_roles_preserves_a_template_it_did_not_write(self):
        self._migrate_to(("access", "0004_seed_system_roles"))
        state = ("access", "0004_seed_system_roles")
        historical = self._historical(state)
        Role = historical.get_model("access", "Role")
        RolePermission = historical.get_model("access", "RolePermission")

        kept = Role.objects.get(key="team_member", organization__isnull=True)
        Role.objects.filter(pk=kept.pk).update(name="Tenant-owned team role")

        seed = import_module("apps.access.migrations.0004_seed_system_roles")
        seed.unseed_system_roles(historical, None)

        self.assertEqual(
            set(Role.objects.values_list("key", flat=True)), {"team_member"}
        )
        self.assertTrue(RolePermission.objects.filter(role=kept).exists())

    def test_reverse_provisioning_preserves_a_tenant_edited_instance(self):
        organization = self._provisioned_organization("Edited")
        edited = Role.objects.get(organization=organization, key="observer")
        Role.objects.filter(pk=edited.pk).update(name="Client observer")

        # The reverse function itself, not a schema rollback: the owner's
        # membership references its role, so `migrate access` alone cannot run
        # after Phase 3 (the documented §5.9 order handles that elsewhere).
        removed = remove_provisioned_role_instances(
            organization=organization,
            presets=SYSTEM_ROLE_PRESETS,
            role_model=Role,
            role_permission_model=RolePermission,
        )

        self.assertEqual(removed, 7)
        self.assertTrue(Role.objects.filter(pk=edited.pk).exists())
        self.assertEqual(Role.objects.filter(organization=organization).count(), 1)

    def test_reverse_provisioning_preserves_a_custom_role_with_a_seeded_key(self):
        organization = self._provisioned_organization("Custom key")
        Role.objects.filter(organization=organization, key="team_member").delete()
        custom = Role.objects.create(
            organization=organization,
            key="team_member",
            name="Team member (tenant)",
            description="Tenant-defined",
            scope_type="team",
            is_system=False,
        )
        RolePermission.objects.create(role=custom, permission_id="team.view")

        removed = remove_provisioned_role_instances(
            organization=organization,
            presets=SYSTEM_ROLE_PRESETS,
            role_model=Role,
            role_permission_model=RolePermission,
        )

        self.assertEqual(removed, 7)
        self.assertTrue(Role.objects.filter(pk=custom.pk).exists())
        self.assertEqual(Role.objects.filter(organization=organization).count(), 1)

    def test_reverse_provisioning_preserves_a_deactivated_instance(self):
        """Deactivation is a tenant edit, so the instance is no longer ours."""
        organization = self._provisioned_organization("Inactive instance")
        preset = next(p for p in SYSTEM_ROLE_PRESETS if p.key == "team_member")
        instance = Role.objects.get(organization=organization, key=preset.key)
        links_before = set(
            RolePermission.objects.filter(role=instance).values_list(
                "permission_id", flat=True
            )
        )
        self.assertEqual(links_before, set(preset.permission_codes))
        Role.objects.filter(pk=instance.pk).update(is_active=False)

        removed = remove_provisioned_role_instances(
            organization=organization,
            presets=SYSTEM_ROLE_PRESETS,
            role_model=Role,
            role_permission_model=RolePermission,
        )
        self.assertEqual(removed, 7)

        kept = Role.objects.get(pk=instance.pk)
        self.assertFalse(kept.is_active)
        self.assertTrue(kept.is_system)
        self.assertEqual(kept.key, preset.key)
        self.assertEqual(kept.name, preset.name)
        self.assertEqual(kept.description, preset.description)
        self.assertEqual(kept.scope_type, preset.scope_type)
        self.assertEqual(kept.organization_id, organization.pk)
        self.assertEqual(
            set(
                RolePermission.objects.filter(role=kept).values_list(
                    "permission_id", flat=True
                )
            ),
            links_before,
        )
        # Only the seven untouched instances were removed.
        self.assertEqual(Role.objects.filter(organization=organization).count(), 1)

    def test_reverse_system_roles_preserves_a_deactivated_template(self):
        self._migrate_to(("access", "0004_seed_system_roles"))
        state = ("access", "0004_seed_system_roles")
        historical = self._historical(state)
        Role = historical.get_model("access", "Role")
        RolePermission = historical.get_model("access", "RolePermission")
        preset = next(p for p in SYSTEM_ROLE_PRESETS if p.key == "admin")
        admin_template = Role.objects.get(key=preset.key, organization__isnull=True)
        links_before = set(
            RolePermission.objects.filter(role=admin_template).values_list(
                "permission_id", flat=True
            )
        )
        self.assertEqual(links_before, set(preset.permission_codes))
        Role.objects.filter(pk=admin_template.pk).update(is_active=False)

        seed = import_module("apps.access.migrations.0004_seed_system_roles")
        seed.unseed_system_roles(historical, None)

        kept = Role.objects.get(pk=admin_template.pk)
        self.assertFalse(kept.is_active)
        self.assertEqual(kept.name, preset.name)
        self.assertEqual(kept.scope_type, preset.scope_type)
        self.assertEqual(set(Role.objects.values_list("key", flat=True)), {preset.key})
        self.assertEqual(
            set(
                RolePermission.objects.filter(role=kept).values_list(
                    "permission_id", flat=True
                )
            ),
            links_before,
        )

    # -- provisioning -------------------------------------------------------
    def test_reverse_provisioning_removes_only_instances(self):
        owner = make_user("migration-reverse@example.com")
        organization = create_organization(name="Migrated", description="", owner=owner)
        self.assertEqual(Role.objects.filter(organization=organization).count(), 8)

        # Phase 3 FKs are PROTECT, so the dependent apps come back first.
        self._unwind_phase3()
        self._migrate_to(("access", "0004_seed_system_roles"))

        self.assertFalse(Role.objects.filter(organization=organization).exists())
        self.assertEqual(Role.objects.filter(organization__isnull=True).count(), 8)
        self.assertTrue(Organization.objects.filter(pk=organization.pk).exists())
        self.assertNotIn(
            ("access", "0005_provision_organization_roles"), self._applied()
        )

    def test_reverse_provisioning_fails_safely_when_an_instance_is_referenced(self):
        """Real reference, no patch: the organization owner holds its role.

        At this point in the graph the historical ``access`` state predates
        ``organizations/0002``, so ``related_reference_counts`` cannot see the
        membership relation and PostgreSQL's ``PROTECT`` constraint is what
        refuses the delete. Either way the reverse fails closed and the applied
        state is unchanged; the important property is that nothing is deleted.
        """
        from django.db import IntegrityError

        from apps.access import provisioning

        owner = make_user("migration-referenced@example.com")
        organization = create_organization(
            name="Referenced", description="", owner=owner
        )

        with self.assertRaises((provisioning.RoleInstanceReferenced, IntegrityError)):
            self._migrate_to(("access", "0004_seed_system_roles"))

        self.assertEqual(Role.objects.filter(organization=organization).count(), 8)
        self.assertEqual(Role.objects.filter(organization__isnull=True).count(), 8)
        self.assertIn(("access", "0005_provision_organization_roles"), self._applied())

    def test_reverse_stage_c_is_clean_before_provisioning(self):
        """Reversing to stage A drops the FK without deleting organizations."""
        owner = make_user("migration-stage-a@example.com")
        organization = create_organization(name="Stage A", description="", owner=owner)
        self._unwind_phase3()
        self._migrate_to(("access", "0001_initial"))
        self.assertNotIn(("access", "0002_role_organization"), self._applied())
        self.assertTrue(Organization.objects.filter(pk=organization.pk).exists())

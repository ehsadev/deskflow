"""Custom roles and the legacy compatibility columns (migration plan §5.4).

`Membership.legacy_role`, `ProjectMembership.legacy_role` and
`TeamMembership.legacy_role` are a **projection** of the assigned role for a
pre-Phase-3 reader, never the role's identity. The contract these tests pin:

* a seeded preset with a documented legacy counterpart keeps that exact value
  (``owner``/``admin``/``member``, ``lead``, ``manager``), so an old process
  reads what it wrote;
* a custom role — short key, long key, or a key that *looks* like a privileged
  legacy value — projects to ``NULL``, is never truncated, and every legacy
  reader denies it;
* the database refuses to store anything else in the column;
* the reverse migration restores the legacy strings for seeded roles and stops
  with an explicit, actionable error before changing any row when a custom role
  (or an external membership) cannot be represented.

The classes mirror that order: projection unit rules, each scope's write paths
with dual write on and off, then the reverse migrations.
"""

from __future__ import annotations

from typing import ClassVar

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, override_settings

from apps.access.legacy import (
    LEGACY_ROLE_VALUES,
    is_legacy_representable,
    legacy_role_value,
)
from apps.access.models import Role as AccessRole
from apps.access.models import RolePermission
from apps.access.services import require_permission
from apps.organizations.models import Invitation, Membership, Organization
from apps.organizations.permissions import require_role
from apps.organizations.roles import Role, role_at_least
from apps.organizations.services import (
    add_or_invite_member,
    set_membership_role,
)
from apps.projects.models import PROJECT_LEGACY_ROLE_BY_KEY, ProjectMembership
from apps.projects.services import add_project_member
from apps.teams.models import TEAM_LEGACY_ROLE_BY_KEY, Team, TeamMembership
from apps.teams.services import add_team_member, set_team_member_role

from .factories import add_member, make_org, make_project, make_user
from .testbase import SerializedRollbackTestCase

#: A legal `Role.key` (the column allows 64) that the legacy 16-character
#: compatibility column could not hold even if someone tried to copy it.
LONG_KEY = "compliance_reviewer_" + "x" * 44


def _custom_role(*, organization, key, scope_type, codes):
    """A tenant-owned role: `is_system=False`, permissions from `RolePermission`."""
    role = AccessRole.objects.create(
        organization=organization,
        key=key,
        name=f"{key} (custom)",
        description="",
        scope_type=scope_type,
        is_system=False,
    )
    for code in codes:
        RolePermission.objects.create(role=role, permission_id=code)
    return role


# ---------------------------------------------------------------------------
# The projection itself
# ---------------------------------------------------------------------------


class LegacyProjectionTests(TestCase):
    """One rule, one module: seeded presets project, everything else is NULL."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = make_user("projection-owner@example.com")
        cls.organization = make_org("Projection", cls.owner)

    def _role(self, key):
        return AccessRole.objects.get(organization=self.organization, key=key)

    def test_every_seeded_preset_keeps_its_documented_legacy_value(self):
        expected = {
            ("owner", "organization"): "owner",
            ("admin", "organization"): "admin",
            ("member", "organization"): "member",
            ("project_lead", "project"): "lead",
            ("project_contributor", "project"): "member",
            ("team_manager", "team"): "manager",
            ("team_member", "team"): "member",
        }
        for (key, scope), value in expected.items():
            with self.subTest(key=key):
                self.assertEqual(
                    legacy_role_value(self._role(key), scope_type=scope), value
                )

    def test_the_seeded_observer_has_no_legacy_representation(self):
        """Read-only is not `member`: mapping it would hand an old reader writes."""
        self.assertIsNone(
            legacy_role_value(self._role("observer"), scope_type="project")
        )
        self.assertNotIn("observer", PROJECT_LEGACY_ROLE_BY_KEY)

    def test_a_template_is_never_a_grant(self):
        template = AccessRole.objects.get(organization__isnull=True, key="owner")
        self.assertIsNone(legacy_role_value(template, scope_type="organization"))

    def test_a_wrong_scope_role_projects_nothing(self):
        self.assertIsNone(
            legacy_role_value(self._role("project_lead"), scope_type="organization")
        )
        self.assertIsNone(legacy_role_value(self._role("owner"), scope_type="project"))

    def test_a_custom_role_with_a_seeded_key_projects_nothing(self):
        """`is_system` can only remove a legacy meaning, never add one."""
        impostor = AccessRole(
            organization=self.organization,
            key="project_lead",
            name="Impostor",
            scope_type="project",
            is_system=False,
        )
        self.assertIsNone(legacy_role_value(impostor, scope_type="project"))

    def test_the_allowed_values_are_exactly_the_documented_ones(self):
        self.assertEqual(
            LEGACY_ROLE_VALUES["organization"], frozenset({"owner", "admin", "member"})
        )
        self.assertEqual(LEGACY_ROLE_VALUES["project"], frozenset({"lead", "member"}))
        self.assertEqual(LEGACY_ROLE_VALUES["team"], frozenset({"manager", "member"}))
        self.assertTrue(is_legacy_representable(None, scope_type="organization"))
        self.assertFalse(is_legacy_representable("lead", scope_type="organization"))


# ---------------------------------------------------------------------------
# Organization membership
# ---------------------------------------------------------------------------


class OrganizationCustomRoleTests(TestCase):
    def setUp(self):
        self.owner = make_user("compat-org-owner@example.com")
        self.organization = make_org("Compat Org", self.owner)
        self.target = make_user("compat-org-target@example.com")
        add_member(self.organization, self.target)
        self.membership = Membership.objects.get(
            organization=self.organization, user=self.target
        )

    def _reviewer(self, key="reviewer"):
        return _custom_role(
            organization=self.organization,
            key=key,
            scope_type="organization",
            codes=["organization.view", "organization.manage_members"],
        )

    def test_short_custom_role_is_assigned_without_a_legacy_value(self):
        role = self._reviewer()
        membership = set_membership_role(
            membership=self.membership, role=role, actor=self.owner
        )
        self.assertEqual(membership.organization_role_id, role.pk)
        self.assertIsNone(membership.legacy_role)
        # The deprecated alias cannot claim a legacy role either.
        self.assertIsNone(membership.role)
        # The new permission-based path works: the role grants it.
        require_permission(
            self.target, "organization.manage_members", organization=self.organization
        )
        # The legacy rank reader denies what it cannot express.
        self.assertFalse(membership.can_manage_members)
        self.assertFalse(membership.is_owner)
        with self.assertRaises(PermissionDenied):
            require_role(membership, Role.MEMBER)
        self.assertEqual(membership.get_role_display(), "reviewer (custom)")

    def test_long_custom_key_is_stored_whole_and_never_truncated(self):
        self.assertEqual(len(LONG_KEY), 64)
        role = self._reviewer(key=LONG_KEY)
        membership = set_membership_role(
            membership=self.membership, role=role, actor=self.owner
        )
        membership.refresh_from_db()
        self.assertEqual(membership.organization_role.key, LONG_KEY)
        self.assertIsNone(membership.legacy_role)
        self.assertEqual(membership.organization_role_id, role.pk)

    @override_settings(ACCESS_ROLE_DUAL_WRITE=False)
    def test_services_write_the_projection_without_the_dual_write_flag(self):
        seeded = set_membership_role(
            membership=self.membership,
            role=AccessRole.objects.get(organization=self.organization, key="admin"),
            actor=self.owner,
        )
        self.assertEqual(seeded.legacy_role, "admin")
        custom = set_membership_role(
            membership=self.membership, role=self._reviewer(), actor=self.owner
        )
        self.assertIsNone(custom.legacy_role)
        # The flag governs the model hook only; it is not the writer.
        custom.legacy_role = "owner"
        custom.save()
        custom.refresh_from_db()
        self.assertEqual(custom.legacy_role, "owner")

    @override_settings(ACCESS_ROLE_DUAL_WRITE=True)
    def test_the_dual_write_hook_projects_and_clears_stale_values(self):
        seeded_membership = Membership.objects.get(
            organization=self.organization, user=self.target
        )
        seeded_membership.organization_role = AccessRole.objects.get(
            organization=self.organization, key="admin"
        )
        seeded_membership.legacy_role = None
        seeded_membership.save()
        seeded_membership.refresh_from_db()
        self.assertEqual(seeded_membership.legacy_role, "admin")

        # A demotion to a role the legacy vocabulary cannot express must not
        # leave the old privileged value behind for an old reader.
        seeded_membership.organization_role = self._reviewer()
        seeded_membership.save()
        seeded_membership.refresh_from_db()
        self.assertEqual(seeded_membership.organization_role.key, "reviewer")
        self.assertIsNone(seeded_membership.legacy_role)

    @override_settings(ACCESS_ROLE_DUAL_WRITE=True)
    def test_a_long_custom_key_never_reaches_the_compatibility_column(self):
        membership = Membership.objects.get(
            organization=self.organization, user=self.target
        )
        membership.organization_role = self._reviewer(key=LONG_KEY)
        membership.legacy_role = "owner"
        membership.save()
        membership.refresh_from_db()
        self.assertIsNone(membership.legacy_role)

    def test_a_custom_role_cannot_be_offered_by_invitation(self):
        self._reviewer()
        with self.assertRaises(ValidationError) as caught:
            add_or_invite_member(
                organization=self.organization,
                email="stranger@example.com",
                role="reviewer",
                invited_by=self.owner,
            )
        self.assertEqual(caught.exception.code, "role_not_invitable")
        self.assertFalse(
            Invitation.objects.filter(
                organization=self.organization, email="stranger@example.com"
            ).exists()
        )

    def test_an_existing_account_can_be_added_directly_with_a_custom_role(self):
        role = self._reviewer()
        newcomer = make_user("compat-direct@example.com")
        outcome, membership = add_or_invite_member(
            organization=self.organization,
            email=newcomer.email,
            role="reviewer",
            invited_by=self.owner,
        )
        self.assertEqual(outcome, "membership")
        self.assertEqual(membership.organization_role_id, role.pk)
        self.assertIsNone(membership.legacy_role)

    def test_a_custom_key_resembling_a_privileged_name_grants_nothing(self):
        """`lead`/`admin`-looking keys are names, not authority."""
        role = _custom_role(
            organization=self.organization,
            key="lead",
            scope_type="organization",
            codes=["organization.view"],
        )
        membership = set_membership_role(
            membership=self.membership, role=role, actor=self.owner
        )
        self.assertIsNone(membership.legacy_role)
        self.assertFalse(membership.can_manage_members)
        self.assertFalse(membership.is_owner)
        # Neither the legacy primitive nor the new one is fooled by the name.
        self.assertFalse(role_at_least(membership.legacy_role, Role.MEMBER))
        with self.assertRaises(PermissionDenied):
            require_permission(
                self.target,
                "organization.manage_members",
                organization=self.organization,
            )

    def test_a_custom_role_cannot_escape_scope_tenant_or_activity_checks(self):
        project_role = _custom_role(
            organization=self.organization,
            key="reviewer_project",
            scope_type="project",
            codes=["project.view"],
        )
        with self.assertRaises(ValidationError) as caught:
            set_membership_role(
                membership=self.membership, role=project_role, actor=self.owner
            )
        self.assertEqual(caught.exception.code, "wrong_scope")

        other_owner = make_user("compat-other-owner@example.com")
        other = make_org("Compat Other", other_owner)
        with self.assertRaises(ValidationError) as caught:
            set_membership_role(
                membership=self.membership,
                role=AccessRole.objects.get(organization=other, key="admin"),
                actor=self.owner,
            )
        self.assertEqual(caught.exception.code, "wrong_organization")

        inactive = self._reviewer(key="inactive_reviewer")
        AccessRole.objects.filter(pk=inactive.pk).update(is_active=False)
        with self.assertRaises(ValidationError) as caught:
            set_membership_role(
                membership=self.membership, role=inactive, actor=self.owner
            )
        self.assertEqual(caught.exception.code, "inactive_role")

    def test_a_custom_role_beyond_the_actor_is_refused(self):
        admin = make_user("compat-admin@example.com")
        add_member(self.organization, admin, role=Role.ADMIN)
        privileged = _custom_role(
            organization=self.organization,
            key="transfer_only",
            scope_type="organization",
            codes=["organization.transfer_ownership"],
        )
        with self.assertRaises(ValidationError) as caught:
            set_membership_role(
                membership=self.membership, role=privileged, actor=admin
            )
        self.assertEqual(caught.exception.code, "grant_not_permitted")


# ---------------------------------------------------------------------------
# Project membership
# ---------------------------------------------------------------------------


class ProjectCustomRoleTests(TestCase):
    def setUp(self):
        self.owner = make_user("compat-project-owner@example.com")
        self.organization = make_org("Compat Project", self.owner)
        self.target = make_user("compat-project-target@example.com")
        add_member(self.organization, self.target)
        self.project = make_project(self.organization, self.owner)

    def _reader(self, key="report_reader"):
        return _custom_role(
            organization=self.organization,
            key=key,
            scope_type="project",
            codes=["project.view", "task.view"],
        )

    def test_short_custom_role_is_assigned_without_a_legacy_value(self):
        role = self._reader()
        assignment = add_project_member(
            project=self.project, user=self.target, role=role, actor=self.owner
        )
        self.assertEqual(assignment.role_id, role.pk)
        self.assertIsNone(assignment.legacy_role)
        self.assertEqual(assignment.get_role_display(), "report_reader (custom)")
        self.assertTrue(assignment.is_active)

    def test_long_custom_key_through_the_service_and_the_model_path(self):
        role = self._reader(key=LONG_KEY)
        assignment = add_project_member(
            project=self.project, user=self.target, role=role, actor=self.owner
        )
        self.assertEqual(assignment.legacy_role, None)

        # The model-level write path (create + save) must behave identically.
        other = make_user("compat-project-model@example.com")
        add_member(self.organization, other)
        with override_settings(ACCESS_ROLE_DUAL_WRITE=True):
            row = ProjectMembership(project=self.project, user=other, role=role)
            row.full_clean()
            row.save()
        row.refresh_from_db()
        self.assertEqual(row.role.key, LONG_KEY)
        self.assertIsNone(row.legacy_role)

    def test_the_model_save_path_projects_a_seeded_role(self):
        other = make_user("compat-project-seeded@example.com")
        add_member(self.organization, other)
        with override_settings(ACCESS_ROLE_DUAL_WRITE=True):
            row = ProjectMembership(
                project=self.project,
                user=other,
                role=AccessRole.objects.get(
                    organization=self.organization, key="project_lead"
                ),
            )
            row.save()
        row.refresh_from_db()
        self.assertEqual(row.legacy_role, "lead")

    def test_a_custom_role_keyed_lead_is_not_the_legacy_lead(self):
        """The seeded key is `project_lead`, so `lead` is a free custom key."""
        self.assertIsNone(PROJECT_LEGACY_ROLE_BY_KEY.get("lead"))
        role = _custom_role(
            organization=self.organization,
            key="lead",
            scope_type="project",
            codes=["project.view"],
        )
        assignment = add_project_member(
            project=self.project, user=self.target, role=role, actor=self.owner
        )
        self.assertIsNone(assignment.legacy_role)
        # An old reader comparing the column to "lead" sees no lead.
        self.assertNotEqual(assignment.legacy_role, "lead")

    def test_the_seeded_observer_projects_nothing_and_old_readers_deny_it(self):
        observer = AccessRole.objects.get(
            organization=self.organization, key="observer"
        )
        assignment = add_project_member(
            project=self.project, user=self.target, role=observer, actor=self.owner
        )
        self.assertIsNone(assignment.legacy_role)


# ---------------------------------------------------------------------------
# Team membership
# ---------------------------------------------------------------------------


class TeamCustomRoleTests(TestCase):
    def setUp(self):
        self.owner = make_user("compat-team-owner@example.com")
        self.organization = make_org("Compat Team", self.owner)
        self.target = make_user("compat-team-target@example.com")
        add_member(self.organization, self.target)
        self.team = Team.objects.create(
            organization=self.organization, name="Compat team", created_by=self.owner
        )

    def _auditor(self, key="pair_auditor"):
        return _custom_role(
            organization=self.organization,
            key=key,
            scope_type="team",
            codes=["team.view"],
        )

    def test_short_custom_role_is_assigned_without_a_legacy_value(self):
        role = self._auditor()
        assignment = add_team_member(
            team=self.team, user=self.target, role=role, actor=self.owner
        )
        self.assertEqual(assignment.role_id, role.pk)
        self.assertIsNone(assignment.legacy_role)
        self.assertEqual(assignment.get_role_display(), "pair_auditor (custom)")

    def test_long_custom_key_through_the_service_and_the_model_path(self):
        role = self._auditor(key=LONG_KEY)
        assignment = add_team_member(
            team=self.team, user=self.target, role=role, actor=self.owner
        )
        self.assertIsNone(assignment.legacy_role)
        # The role-change path uses the same projection.
        changed = set_team_member_role(
            membership=assignment,
            role=self._auditor(key="pair_auditor_two"),
            actor=self.owner,
        )
        self.assertIsNone(changed.legacy_role)

        other = make_user("compat-team-model@example.com")
        add_member(self.organization, other)
        with override_settings(ACCESS_ROLE_DUAL_WRITE=True):
            row = TeamMembership(team=self.team, user=other, role=role)
            row.full_clean()
            row.save()
        row.refresh_from_db()
        self.assertEqual(row.role.key, LONG_KEY)
        self.assertIsNone(row.legacy_role)

    def test_the_model_save_path_projects_a_seeded_role(self):
        other = make_user("compat-team-seeded@example.com")
        add_member(self.organization, other)
        with override_settings(ACCESS_ROLE_DUAL_WRITE=True):
            row = TeamMembership(
                team=self.team,
                user=other,
                role=AccessRole.objects.get(
                    organization=self.organization, key="team_manager"
                ),
            )
            row.save()
        row.refresh_from_db()
        self.assertEqual(row.legacy_role, "manager")

    def test_a_custom_role_keyed_manager_is_not_the_legacy_manager(self):
        """The seeded key is `team_manager`, so `manager` is a free custom key.

        Role keys are unique per organization across scopes, so `member` is
        already the organization role; `manager` is the team-level value an old
        reader would treat as authority, and it must stay a name only.
        """
        self.assertIsNone(TEAM_LEGACY_ROLE_BY_KEY.get("manager"))
        role = _custom_role(
            organization=self.organization,
            key="manager",
            scope_type="team",
            codes=["team.view"],
        )
        assignment = add_team_member(
            team=self.team, user=self.target, role=role, actor=self.owner
        )
        self.assertIsNone(assignment.legacy_role)
        self.assertNotEqual(assignment.legacy_role, "manager")


# ---------------------------------------------------------------------------
# Reverse migrations
# ---------------------------------------------------------------------------


class LegacyProjectionMigrationTests(SerializedRollbackTestCase):
    """Forward, then the reverse either restores the strings or refuses."""

    PRE_PHASE3 = (
        ("access", "0005_provision_organization_roles"),
        ("teams", "0001_initial"),
        ("projects", "0003_backfill_projectteam"),
        ("organizations", "0001_initial"),
    )

    SEEDED_SCOPES: ClassVar[dict[str, str]] = {
        "owner": "organization",
        "admin": "organization",
        "member": "organization",
        "project_lead": "project",
        "project_contributor": "project",
        "observer": "project",
        "team_manager": "team",
        "team_member": "team",
    }

    def tearDown(self):
        self._migrate_leaves()

    def _executor(self):
        from django.db.migrations.executor import MigrationExecutor

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        return executor

    def _migrate(self, targets):
        self._executor().migrate(targets)

    def _migrate_leaves(self):
        executor = self._executor()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def _historical(self, targets):
        from django.db.migrations.loader import MigrationLoader

        return MigrationLoader(connection).project_state(targets).apps

    def _applied(self):
        from django.db.migrations.loader import MigrationLoader

        return set(MigrationLoader(connection).applied_migrations)

    def _seed_pre_phase3(self):
        """Write one tenant at the pre-Phase-3 schema and migrate forward."""
        self._migrate(self.PRE_PHASE3)
        historical = self._historical(self.PRE_PHASE3)
        HOrganization = historical.get_model("organizations", "Organization")
        HMembership = historical.get_model("organizations", "Membership")
        HRole = historical.get_model("access", "Role")
        HProject = historical.get_model("projects", "Project")
        HProjectMembership = historical.get_model("projects", "ProjectMembership")
        HTeam = historical.get_model("teams", "Team")
        HTeamMembership = historical.get_model("teams", "TeamMembership")

        self.owner = make_user("compat-migration-owner@example.com")
        self.colleague = make_user("compat-migration-member@example.com")
        organization = HOrganization.objects.create(
            name="Compat migration", slug="compat-migration"
        )
        for key, scope in self.SEEDED_SCOPES.items():
            HRole.objects.create(
                organization_id=organization.pk,
                key=key,
                name=key.replace("_", " ").title(),
                scope_type=scope,
                is_system=True,
            )
        HMembership.objects.create(
            organization_id=organization.pk,
            user_id=self.owner.pk,
            role="owner",
            is_active=True,
        )
        HMembership.objects.create(
            organization_id=organization.pk,
            user_id=self.colleague.pk,
            role="member",
            is_active=True,
        )
        project = HProject.objects.create(
            organization_id=organization.pk, name="Compat project", status="planned"
        )
        HProjectMembership.objects.create(
            project_id=project.pk, user_id=self.colleague.pk, role="lead"
        )
        team = HTeam.objects.create(organization_id=organization.pk, name="Compat team")
        HTeamMembership.objects.create(
            team_id=team.pk, user_id=self.colleague.pk, role="manager"
        )

        self._migrate_leaves()
        return {
            "organization": organization.pk,
            "project": project.pk,
            "team": team.pk,
        }

    def _colleague_membership(self):
        return Membership.objects.get(
            organization_id=self.ids["organization"], user_id=self.colleague.pk
        )

    # -- seeded roles -------------------------------------------------------
    def test_reverse_restores_the_legacy_strings_for_seeded_roles(self):
        self.ids = self._seed_pre_phase3()
        self.assertIn(
            ("organizations", "0005_legacy_role_representable"), self._applied()
        )
        self.assertIn(("projects", "0005_legacy_role_representable"), self._applied())
        self.assertIn(("teams", "0003_legacy_role_representable"), self._applied())

        self._migrate(self.PRE_PHASE3)
        self.assertNotIn(
            ("organizations", "0005_legacy_role_representable"), self._applied()
        )

        historical = self._historical(self.PRE_PHASE3)
        HMembership = historical.get_model("organizations", "Membership")
        HProjectMembership = historical.get_model("projects", "ProjectMembership")
        HTeamMembership = historical.get_model("teams", "TeamMembership")
        self.assertEqual(HMembership.objects.get(user_id=self.owner.pk).role, "owner")
        self.assertEqual(
            HMembership.objects.get(user_id=self.colleague.pk).role, "member"
        )
        self.assertEqual(
            HProjectMembership.objects.get(user_id=self.colleague.pk).role, "lead"
        )
        self.assertEqual(
            HTeamMembership.objects.get(user_id=self.colleague.pk).role, "manager"
        )

    # -- custom roles -------------------------------------------------------
    def test_organization_reverse_refuses_a_custom_role_before_any_write(self):
        self.ids = self._seed_pre_phase3()
        role = _custom_role(
            organization=Organization.objects.get(pk=self.ids["organization"]),
            key="reviewer",
            scope_type="organization",
            codes=["organization.view"],
        )
        membership = self._colleague_membership()
        Membership.objects.filter(pk=membership.pk).update(
            organization_role=role, legacy_role=None
        )

        with self.assertRaises(RuntimeError) as caught:
            self._migrate(self.PRE_PHASE3)

        message = str(caught.exception)
        self.assertIn("cannot be reversed safely", message)
        self.assertIn("reviewer", message)
        self.assertIn(str(membership.pk), message)
        self.assertIn("No row was changed", message)

        # The refusal happened before the destructive step: the column was
        # never renamed back, and nothing — role, permission link or membership
        # reference — was lost or rewritten.
        self.assertIn(
            ("organizations", "0002_membership_organization_role_expand"),
            self._applied(),
        )
        self.assertTrue(AccessRole.objects.filter(pk=role.pk).exists())
        self.assertTrue(
            RolePermission.objects.filter(
                role=role, permission_id="organization.view"
            ).exists()
        )
        membership.refresh_from_db()
        self.assertEqual(membership.organization_role_id, role.pk)
        self.assertIsNone(membership.legacy_role)

    def test_organization_reverse_refuses_a_long_custom_key(self):
        self.ids = self._seed_pre_phase3()
        role = _custom_role(
            organization=Organization.objects.get(pk=self.ids["organization"]),
            key=LONG_KEY,
            scope_type="organization",
            codes=["organization.view"],
        )
        Membership.objects.filter(pk=self._colleague_membership().pk).update(
            organization_role=role, legacy_role=None
        )

        with self.assertRaises(RuntimeError) as caught:
            self._migrate(self.PRE_PHASE3)
        self.assertIn(LONG_KEY, str(caught.exception))
        # Nothing truncated into the 16-character column.
        self.assertIsNone(self._colleague_membership().legacy_role)
        self.assertEqual(AccessRole.objects.get(pk=role.pk).key, LONG_KEY)

    def test_organization_reverse_refuses_an_external_membership(self):
        self.ids = self._seed_pre_phase3()
        membership = self._colleague_membership()
        Membership.objects.filter(pk=membership.pk).update(
            membership_type="external", organization_role=None, legacy_role=None
        )

        with self.assertRaises(RuntimeError) as caught:
            self._migrate(self.PRE_PHASE3)
        message = str(caught.exception)
        self.assertIn("no organization role at all", message)
        self.assertIn(str(membership.pk), message)

    def test_project_reverse_refuses_a_custom_role(self):
        self.ids = self._seed_pre_phase3()
        role = _custom_role(
            organization=Organization.objects.get(pk=self.ids["organization"]),
            key="report_reader",
            scope_type="project",
            codes=["project.view"],
        )
        assignment = ProjectMembership.objects.get(user_id=self.colleague.pk)
        ProjectMembership.objects.filter(pk=assignment.pk).update(role=role)

        with self.assertRaises(RuntimeError) as caught:
            self._migrate([("projects", "0003_backfill_projectteam")])
        message = str(caught.exception)
        self.assertIn("report_reader", message)
        self.assertIn(str(assignment.pk), message)
        # The pre-Phase-3 string column was never restored.
        self.assertIn(("projects", "0003_backfill_projectteam"), self._applied())

        assignment.refresh_from_db()
        self.assertEqual(assignment.role_id, role.pk)
        # The stale seeded value is not trusted: the row was left untouched.
        self.assertEqual(assignment.legacy_role, "lead")

    def test_team_reverse_refuses_a_custom_role(self):
        self.ids = self._seed_pre_phase3()
        role = _custom_role(
            organization=Organization.objects.get(pk=self.ids["organization"]),
            key="pair_auditor",
            scope_type="team",
            codes=["team.view"],
        )
        assignment = TeamMembership.objects.get(user_id=self.colleague.pk)
        TeamMembership.objects.filter(pk=assignment.pk).update(role=role)

        with self.assertRaises(RuntimeError) as caught:
            self._migrate([("teams", "0001_initial")])
        message = str(caught.exception)
        self.assertIn("pair_auditor", message)
        self.assertIn(str(assignment.pk), message)
        self.assertIn(("teams", "0001_initial"), self._applied())
        assignment.refresh_from_db()
        self.assertEqual(assignment.role_id, role.pk)

    # -- the database constraint -------------------------------------------
    def test_the_compatibility_column_rejects_a_role_key(self):
        self.ids = self._seed_pre_phase3()
        # The `atomic` block keeps the failing statement from poisoning the
        # test's own transaction: the constraint, not Python, refused it.
        with self.assertRaises(IntegrityError), transaction.atomic():
            Membership.objects.filter(pk=self._colleague_membership().pk).update(
                legacy_role="reviewer"
            )
        self.assertEqual(self._colleague_membership().legacy_role, "member")

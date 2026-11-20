"""Phase 3: roles as foreign keys, membership type, and assignment revocation.

The tests are grouped by contract:

* ``Phase3MigrationTests`` — the data migration, forwards, backwards and again;
* ``RoleAssignmentTests`` — assignability on all three scopes;
* ``RevocationPropagationTests`` — removing a member revokes, never restores;
* ``MembershipTransitionTests`` — the authoritative type writer;
* ``InvitationAuthorityTests`` — the persisted inviter is the grant authority;
* ``AuthorizationVersionSessionTests`` — the session contract of design §9.5;
* ``ExternalRolloutGateTests`` — the gate ships closed and fails closed.
"""

from __future__ import annotations

import importlib
import sys
import types
from unittest import mock

from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import ProtectedError
from django.test import TestCase, override_settings

from apps.access.models import Role as AccessRole
from apps.organizations.models import (
    Invitation,
    Membership,
    MembershipTransition,
    MembershipType,
)
from apps.organizations.roles import Role
from apps.organizations.rollout import (
    EXPECTED_NOTIFICATION_CONTRACT,
    ExternalMembershipDisabled,
    external_membership_enabled,
    require_external_rollout,
)
from apps.organizations.services import (
    add_or_invite_member,
    convert_membership_type,
    remove_member,
    set_membership_role,
)
from apps.organizations.session import (
    AuthorizationVersionConflict,
    AuthorizationVersionTransactionRequired,
    add_authorization_version,
    establish_authorization_versions,
)
from apps.projects.models import ProjectMembership
from apps.projects.services import add_project_member
from apps.teams.models import Team, TeamMembership
from apps.teams.services import add_team_member, set_team_member_role

from .factories import (
    add_member,
    make_org,
    make_project,
    make_user,
)
from .factories import (
    add_project_member as factory_add_project_member,
)
from .factories import (
    add_team_member as factory_add_team_member,
)
from .testbase import SerializedRollbackTestCase


def _role(organization, key):
    return AccessRole.objects.get(organization=organization, key=key)


# ---------------------------------------------------------------------------
# Migration data contract
# ---------------------------------------------------------------------------


class Phase3MigrationTests(SerializedRollbackTestCase):
    """The backfill maps every legacy value to the tenant's own role instance.

    The three-phase shape is exercised for real: data is written at the
    pre-Phase-3 schema, the migrations run forward, then backwards (restoring the
    legacy strings), then forward again.
    """

    # `access/0005` is listed so `project_state()` includes the access app: it is
    # already applied, so the node is a no-op for the migration plan.
    PRE_PHASE3 = (
        ("access", "0005_provision_organization_roles"),
        ("teams", "0001_initial"),
        ("projects", "0003_backfill_projectteam"),
        ("organizations", "0001_initial"),
    )

    def tearDown(self):
        self._migrate_leaves()

    # -- helpers ------------------------------------------------------------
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

    def test_mapping_tables_cover_every_legacy_value(self):
        organizations = importlib.import_module(
            "apps.organizations.migrations.0003_backfill_membership_role"
        )
        projects = importlib.import_module(
            "apps.projects.migrations.0004_membership_role_fk"
        )
        teams = importlib.import_module("apps.teams.migrations.0002_membership_role_fk")

        self.assertEqual(
            organizations.MEMBERSHIP_ROLE_KEYS,
            {"owner": "owner", "admin": "admin", "member": "member"},
        )
        self.assertEqual(
            projects.PROJECT_ROLE_KEYS,
            {"lead": "project_lead", "member": "project_contributor"},
        )
        self.assertEqual(
            teams.TEAM_ROLE_KEYS,
            {"manager": "team_manager", "member": "team_member"},
        )
        # Reverse tables are exact inverses: a reverse migration cannot guess.
        self.assertEqual(
            organizations.MEMBERSHIP_LEGACY_VALUES,
            {v: k for k, v in organizations.MEMBERSHIP_ROLE_KEYS.items()},
        )
        self.assertEqual(
            projects.PROJECT_LEGACY_VALUES,
            {v: k for k, v in projects.PROJECT_ROLE_KEYS.items()},
        )
        self.assertEqual(
            teams.TEAM_LEGACY_VALUES,
            {v: k for k, v in teams.TEAM_ROLE_KEYS.items()},
        )

    def test_forward_maps_every_scope_and_reverse_restores_the_strings(self):
        owner = make_user("migration-phase3@example.com")
        colleague = make_user("migration-phase3-member@example.com")

        self._migrate(self.PRE_PHASE3)
        historical = self._historical(self.PRE_PHASE3)
        HOrganization = historical.get_model("organizations", "Organization")
        HMembership = historical.get_model("organizations", "Membership")
        HRole = historical.get_model("access", "Role")
        HProject = historical.get_model("projects", "Project")
        HProjectMembership = historical.get_model("projects", "ProjectMembership")
        HTeam = historical.get_model("teams", "Team")
        HTeamMembership = historical.get_model("teams", "TeamMembership")

        organization = HOrganization.objects.create(
            name="Migrated tenant", slug="migrated-tenant"
        )
        # One organization-owned instance per seeded key and scope, as
        # `access/0005` leaves them.
        scopes = {
            "owner": "organization",
            "admin": "organization",
            "member": "organization",
            "project_lead": "project",
            "project_contributor": "project",
            "observer": "project",
            "team_manager": "team",
            "team_member": "team",
        }
        for key, scope in scopes.items():
            HRole.objects.create(
                organization_id=organization.pk,
                key=key,
                name=key.replace("_", " ").title(),
                scope_type=scope,
                is_system=True,
            )

        HMembership.objects.create(
            organization_id=organization.pk,
            user_id=owner.pk,
            role="owner",
            is_active=True,
        )
        HMembership.objects.create(
            organization_id=organization.pk,
            user_id=colleague.pk,
            role="member",
            is_active=True,
        )
        project = HProject.objects.create(
            organization_id=organization.pk, name="Migration project", status="planned"
        )
        HProjectMembership.objects.create(
            project_id=project.pk, user_id=colleague.pk, role="lead"
        )
        team = HTeam.objects.create(
            organization_id=organization.pk, name="Migration team"
        )
        HTeamMembership.objects.create(
            team_id=team.pk, user_id=colleague.pk, role="manager"
        )

        # -- forward -------------------------------------------------------
        self._migrate_leaves()
        self.assertIn(
            ("organizations", "0004_organization_role_enforce"), self._applied()
        )
        self.assertIn(("projects", "0004_membership_role_fk"), self._applied())
        self.assertIn(("teams", "0002_membership_role_fk"), self._applied())

        owner_membership = Membership.objects.get(
            organization_id=organization.pk, user_id=owner.pk
        )
        colleague_membership = Membership.objects.get(
            organization_id=organization.pk, user_id=colleague.pk
        )
        self.assertEqual(owner_membership.membership_type, MembershipType.INTERNAL)
        self.assertEqual(colleague_membership.membership_type, MembershipType.INTERNAL)
        self.assertEqual(owner_membership.organization_role.key, "owner")
        self.assertEqual(colleague_membership.organization_role.key, "member")
        self.assertEqual(owner_membership.legacy_role, "owner")

        project_membership = ProjectMembership.objects.get(
            project_id=project.pk, user_id=colleague.pk
        )
        self.assertEqual(project_membership.role.key, "project_lead")
        self.assertTrue(project_membership.is_active)
        team_membership = TeamMembership.objects.get(
            team_id=team.pk, user_id=colleague.pk
        )
        self.assertEqual(team_membership.role.key, "team_manager")
        self.assertTrue(team_membership.is_active)

        # No template and no unresolved reference anywhere.
        self.assertFalse(
            Membership.objects.filter(
                organization_role__organization__isnull=True
            ).exists()
        )
        self.assertFalse(
            ProjectMembership.objects.filter(role__organization__isnull=True).exists()
        )
        self.assertFalse(
            TeamMembership.objects.filter(role__organization__isnull=True).exists()
        )
        self.assertFalse(
            Membership.objects.filter(
                membership_type=MembershipType.INTERNAL,
                organization_role__isnull=True,
            ).exists()
        )

        # -- reverse -------------------------------------------------------
        self._migrate(self.PRE_PHASE3)
        historical = self._historical(self.PRE_PHASE3)
        HMembership = historical.get_model("organizations", "Membership")
        HProjectMembership = historical.get_model("projects", "ProjectMembership")
        HTeamMembership = historical.get_model("teams", "TeamMembership")
        self.assertEqual(
            HMembership.objects.get(user_id=owner.pk).role,
            "owner",
        )
        self.assertEqual(
            HMembership.objects.get(user_id=colleague.pk).role,
            "member",
        )
        self.assertEqual(
            HProjectMembership.objects.get(user_id=colleague.pk).role, "lead"
        )
        self.assertEqual(
            HTeamMembership.objects.get(user_id=colleague.pk).role, "manager"
        )

        # -- forward again (idempotent) ------------------------------------
        self._migrate_leaves()
        self.assertEqual(
            Membership.objects.get(user_id=owner.pk).organization_role.key, "owner"
        )
        self.assertEqual(
            ProjectMembership.objects.get(user_id=colleague.pk).role.key, "project_lead"
        )
        self.assertEqual(
            TeamMembership.objects.get(user_id=colleague.pk).role.key, "team_manager"
        )

    def test_an_unknown_legacy_value_has_no_mapping_and_fails_loudly(self):
        """The forward pass raises instead of substituting a default.

        Each map is a closed lookup: an unrecognised value is absent, which the
        migration turns into a `BackfillError` naming the table, row and value.
        """
        organizations = importlib.import_module(
            "apps.organizations.migrations.0003_backfill_membership_role"
        )
        projects = importlib.import_module(
            "apps.projects.migrations.0004_membership_role_fk"
        )
        teams = importlib.import_module("apps.teams.migrations.0002_membership_role_fk")

        for module in (organizations, projects, teams):
            self.assertTrue(issubclass(module.BackfillError, RuntimeError))
        self.assertIsNone(organizations.MEMBERSHIP_ROLE_KEYS.get("superuser"))
        self.assertIsNone(projects.PROJECT_ROLE_KEYS.get("owner"))
        self.assertIsNone(teams.TEAM_ROLE_KEYS.get("lead"))

    def test_a_role_a_membership_holds_cannot_be_deleted(self):
        """`PROTECT` is the database expression of the audit requirement."""
        owner = make_user("protect@example.com")
        organization = make_org("Protected", owner)
        role = _role(organization, "owner")
        with self.assertRaises(ProtectedError):
            role.delete()
        self.assertTrue(AccessRole.objects.filter(pk=role.pk).exists())


# ---------------------------------------------------------------------------
# Assignment
# ---------------------------------------------------------------------------


class RoleAssignmentTestCase(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.actor_membership = Membership.objects.get(
            organization=self.organization, user=self.owner
        )
        self.target = make_user("target@example.com")
        add_member(self.organization, self.target)
        self.project = make_project(self.organization, self.owner, name="Platform")
        self.team = Team.objects.create(
            organization=self.organization, name="Platform team", created_by=self.owner
        )


class OrganizationRoleAssignmentTests(RoleAssignmentTestCase):
    def test_organization_role_is_assigned_and_legacy_value_follows(self):
        membership = set_membership_role(
            membership=self.target.memberships.get(organization=self.organization),
            role=_role(self.organization, "admin"),
            actor=self.owner,
        )
        self.assertEqual(membership.organization_role.key, "admin")
        self.assertEqual(membership.legacy_role, "admin")
        self.assertEqual(membership.membership_type, MembershipType.INTERNAL)

    def test_global_template_is_rejected(self):
        template = AccessRole.objects.get(organization__isnull=True, key="admin")
        membership = self.target.memberships.get(organization=self.organization)
        with self.assertRaises(ValidationError) as caught:
            set_membership_role(membership=membership, role=template, actor=self.owner)
        self.assertEqual(caught.exception.code, "template_not_assignable")

    def test_cross_tenant_role_is_rejected(self):
        stranger = make_user("stranger@example.com")
        other = make_org("Other", stranger)
        membership = self.target.memberships.get(organization=self.organization)
        with self.assertRaises(ValidationError) as caught:
            set_membership_role(
                membership=membership, role=_role(other, "admin"), actor=self.owner
            )
        self.assertEqual(caught.exception.code, "wrong_organization")

    def test_wrong_scope_role_is_rejected(self):
        membership = self.target.memberships.get(organization=self.organization)
        with self.assertRaises(ValidationError) as caught:
            set_membership_role(
                membership=membership,
                role=_role(self.organization, "project_lead"),
                actor=self.owner,
            )
        self.assertEqual(caught.exception.code, "wrong_scope")

    def test_inactive_role_is_rejected(self):
        role = _role(self.organization, "admin")
        AccessRole.objects.filter(pk=role.pk).update(is_active=False)
        membership = self.target.memberships.get(organization=self.organization)
        with self.assertRaises(ValidationError) as caught:
            set_membership_role(membership=membership, role=role, actor=self.owner)
        self.assertEqual(caught.exception.code, "inactive_role")

    def test_actor_cannot_grant_a_role_beyond_their_own_permissions(self):
        admin = make_user("admin@example.com")
        add_member(self.organization, admin, role=Role.ADMIN)
        membership = self.target.memberships.get(organization=self.organization)
        with self.assertRaises(ValidationError) as caught:
            set_membership_role(
                membership=membership,
                role=_role(self.organization, "owner"),
                actor=admin,
            )
        self.assertEqual(caught.exception.code, "grant_not_permitted")
        membership.refresh_from_db()
        self.assertEqual(membership.organization_role.key, "member")

    def test_actor_without_manage_members_is_refused(self):
        member = make_user("plain@example.com")
        add_member(self.organization, member)
        membership = self.target.memberships.get(organization=self.organization)
        with self.assertRaises(PermissionDenied):
            set_membership_role(
                membership=membership,
                role=_role(self.organization, "admin"),
                actor=member,
            )

    def test_last_owner_cannot_be_demoted(self):
        owner_membership = Membership.objects.get(
            organization=self.organization, user=self.owner
        )
        with self.assertRaises(ValidationError):
            set_membership_role(
                membership=owner_membership,
                role=_role(self.organization, "admin"),
                actor=self.owner,
            )
        owner_membership.refresh_from_db()
        self.assertEqual(owner_membership.organization_role.key, "owner")


class ProjectRoleAssignmentTests(RoleAssignmentTestCase):
    def test_project_role_is_assigned_from_the_tenants_instances(self):
        assignment = add_project_member(
            project=self.project,
            user=self.target,
            role=_role(self.organization, "project_lead"),
            actor=self.owner,
        )
        self.assertEqual(assignment.role.key, "project_lead")
        self.assertEqual(assignment.role.organization_id, self.organization.pk)
        self.assertEqual(assignment.legacy_role, "lead")

    def test_global_template_is_rejected(self):
        template = AccessRole.objects.get(organization__isnull=True, key="project_lead")
        with self.assertRaises(ValidationError) as caught:
            add_project_member(
                project=self.project, user=self.target, role=template, actor=self.owner
            )
        self.assertEqual(caught.exception.code, "template_not_assignable")
        self.assertFalse(ProjectMembership.objects.exists())

    def test_cross_tenant_role_is_rejected(self):
        stranger = make_user("stranger@example.com")
        other = make_org("Other", stranger)
        with self.assertRaises(ValidationError) as caught:
            add_project_member(
                project=self.project,
                user=self.target,
                role=_role(other, "project_contributor"),
                actor=self.owner,
            )
        self.assertEqual(caught.exception.code, "wrong_organization")
        self.assertFalse(ProjectMembership.objects.exists())

    def test_wrong_scope_role_is_rejected(self):
        with self.assertRaises(ValidationError) as caught:
            add_project_member(
                project=self.project,
                user=self.target,
                role=_role(self.organization, "owner"),
                actor=self.owner,
            )
        self.assertEqual(caught.exception.code, "wrong_scope")

    def test_inactive_role_is_rejected(self):
        role = _role(self.organization, "observer")
        AccessRole.objects.filter(pk=role.pk).update(is_active=False)
        with self.assertRaises(ValidationError) as caught:
            add_project_member(
                project=self.project, user=self.target, role=role, actor=self.owner
            )
        self.assertEqual(caught.exception.code, "inactive_role")

    def test_a_user_without_an_active_organization_membership_is_rejected(self):
        outsider = make_user("outsider@example.com")
        with self.assertRaises(ValidationError) as caught:
            add_project_member(
                project=self.project,
                user=outsider,
                role=_role(self.organization, "project_contributor"),
                actor=self.owner,
            )
        self.assertEqual(caught.exception.code, "membership_inactive")
        self.assertFalse(ProjectMembership.objects.exists())

    def test_an_inactive_organization_membership_is_rejected(self):
        Membership.objects.filter(
            organization=self.organization, user=self.target
        ).update(is_active=False)
        with self.assertRaises(ValidationError) as caught:
            add_project_member(
                project=self.project,
                user=self.target,
                role=_role(self.organization, "project_contributor"),
                actor=self.owner,
            )
        self.assertEqual(caught.exception.code, "membership_inactive")

    def test_external_member_may_only_receive_a_client_safe_role(self):
        external = make_user("client@example.com")
        Membership.objects.create(
            organization=self.organization,
            user=external,
            membership_type=MembershipType.EXTERNAL,
            organization_role=None,
            legacy_role=None,
            is_active=True,
        )
        # `observer` is the allowlist; a lead is refused.
        with self.assertRaises(ValidationError) as caught:
            add_project_member(
                project=self.project,
                user=external,
                role=_role(self.organization, "project_lead"),
                actor=self.owner,
            )
        self.assertEqual(caught.exception.code, "role_not_allowed_for_external")
        self.assertFalse(ProjectMembership.objects.exists())

        assignment = add_project_member(
            project=self.project,
            user=external,
            role=_role(self.organization, "observer"),
            actor=self.owner,
        )
        self.assertEqual(assignment.role.key, "observer")

    def test_re_adding_a_revoked_assignment_reactivates_it(self):
        assignment = factory_add_project_member(self.project, self.target)
        ProjectMembership.objects.filter(pk=assignment.pk).update(is_active=False)
        refreshed = add_project_member(
            project=self.project,
            user=self.target,
            role=_role(self.organization, "project_contributor"),
            actor=self.owner,
        )
        self.assertEqual(refreshed.pk, assignment.pk)
        self.assertTrue(refreshed.is_active)


class TeamRoleAssignmentTests(RoleAssignmentTestCase):
    def test_team_role_is_assigned_from_the_tenants_instances(self):
        assignment = add_team_member(
            team=self.team,
            user=self.target,
            role=_role(self.organization, "team_manager"),
            actor=self.owner,
        )
        self.assertEqual(assignment.role.key, "team_manager")
        self.assertEqual(assignment.role.organization_id, self.organization.pk)
        self.assertEqual(assignment.legacy_role, "manager")

    def test_global_template_is_rejected(self):
        template = AccessRole.objects.get(organization__isnull=True, key="team_member")
        with self.assertRaises(ValidationError) as caught:
            add_team_member(
                team=self.team, user=self.target, role=template, actor=self.owner
            )
        self.assertEqual(caught.exception.code, "template_not_assignable")
        self.assertFalse(TeamMembership.objects.exists())

    def test_cross_tenant_and_wrong_scope_roles_are_rejected(self):
        stranger = make_user("stranger@example.com")
        other = make_org("Other", stranger)
        with self.assertRaises(ValidationError) as caught:
            add_team_member(
                team=self.team,
                user=self.target,
                role=_role(other, "team_member"),
                actor=self.owner,
            )
        self.assertEqual(caught.exception.code, "wrong_organization")
        with self.assertRaises(ValidationError) as caught:
            add_team_member(
                team=self.team,
                user=self.target,
                role=_role(self.organization, "project_contributor"),
                actor=self.owner,
            )
        self.assertEqual(caught.exception.code, "wrong_scope")
        self.assertFalse(TeamMembership.objects.exists())

    def test_external_member_cannot_hold_a_team_assignment(self):
        external = make_user("client@example.com")
        Membership.objects.create(
            organization=self.organization,
            user=external,
            membership_type=MembershipType.EXTERNAL,
            organization_role=None,
            legacy_role=None,
            is_active=True,
        )
        with self.assertRaises(ValidationError) as caught:
            add_team_member(
                team=self.team,
                user=external,
                role=_role(self.organization, "team_member"),
                actor=self.owner,
            )
        self.assertEqual(caught.exception.code, "membership_external")
        self.assertFalse(TeamMembership.objects.exists())

    def test_set_team_member_role_validates_the_same_way(self):
        assignment = factory_add_team_member(self.team, self.target)
        updated = set_team_member_role(
            membership=assignment,
            role=_role(self.organization, "team_manager"),
            actor=self.owner,
        )
        self.assertEqual(updated.role.key, "team_manager")
        with self.assertRaises(ValidationError):
            set_team_member_role(
                membership=assignment,
                role=AccessRole.objects.get(
                    organization__isnull=True, key="team_member"
                ),
                actor=self.owner,
            )


# ---------------------------------------------------------------------------
# Revocation
# ---------------------------------------------------------------------------


class RevocationPropagationTests(RoleAssignmentTestCase):
    def setUp(self):
        super().setUp()
        self.target_membership = Membership.objects.get(
            organization=self.organization, user=self.target
        )
        self.project_assignment = factory_add_project_member(self.project, self.target)
        self.team_assignment = factory_add_team_member(self.team, self.target)

    def test_removal_deactivates_both_assignment_kinds_and_keeps_the_rows(self):
        affected = remove_member(
            membership=self.target_membership, acting_membership=self.actor_membership
        )
        self.assertEqual(affected["projects"], [self.project.pk])
        self.assertEqual(affected["teams"], [self.team.pk])
        self.target_membership.refresh_from_db()
        self.assertFalse(self.target_membership.is_active)
        self.project_assignment.refresh_from_db()
        self.team_assignment.refresh_from_db()
        self.assertFalse(self.project_assignment.is_active)
        self.assertFalse(self.team_assignment.is_active)
        self.assertTrue(
            ProjectMembership.objects.filter(pk=self.project_assignment.pk).exists()
        )
        self.assertTrue(
            TeamMembership.objects.filter(pk=self.team_assignment.pk).exists()
        )

    def test_cross_organization_assignments_are_untouched(self):
        stranger = make_user("stranger@example.com")
        other = make_org("Other", stranger)
        other_project = make_project(other, stranger, name="Other project")
        other_team = Team.objects.create(
            organization=other, name="Other team", created_by=stranger
        )
        other_project_assignment = factory_add_project_member(
            other_project, self.target
        )
        other_team_assignment = factory_add_team_member(other_team, self.target)

        remove_member(
            membership=self.target_membership, acting_membership=self.actor_membership
        )

        other_project_assignment.refresh_from_db()
        other_team_assignment.refresh_from_db()
        self.assertTrue(other_project_assignment.is_active)
        self.assertTrue(other_team_assignment.is_active)

    def test_re_invitation_does_not_restore_assignments(self):
        remove_member(
            membership=self.target_membership, acting_membership=self.actor_membership
        )
        # Re-inviting reactivates the membership only.
        Membership.objects.filter(pk=self.target_membership.pk).update(is_active=True)
        self.project_assignment.refresh_from_db()
        self.team_assignment.refresh_from_db()
        self.assertFalse(self.project_assignment.is_active)
        self.assertFalse(self.team_assignment.is_active)

    def test_owner_and_self_removal_safeguards_are_intact(self):
        admin = make_user("admin@example.com")
        admin_membership = add_member(self.organization, admin, role=Role.ADMIN)
        owner_membership = Membership.objects.get(
            organization=self.organization, user=self.owner
        )
        # The only owner cannot be removed, even by an administrator.
        with self.assertRaises(ValidationError):
            remove_member(
                membership=owner_membership, acting_membership=admin_membership
            )
        with self.assertRaises(ValidationError):
            remove_member(
                membership=self.target_membership,
                acting_membership=self.target_membership,
            )


# ---------------------------------------------------------------------------
# Membership type transitions
# ---------------------------------------------------------------------------


class MembershipTransitionTests(RoleAssignmentTestCase):
    def setUp(self):
        super().setUp()
        self.membership = Membership.objects.get(
            organization=self.organization, user=self.target
        )
        self.project_assignment = factory_add_project_member(self.project, self.target)
        self.team_assignment = factory_add_team_member(self.team, self.target)

    def _enable_gate(self):
        return mock.patch(
            "apps.organizations.rollout.external_membership_enabled", return_value=True
        )

    def test_gate_closed_refuses_to_produce_external_and_writes_nothing(self):
        version = self.membership.authorization_version
        with self.assertRaises(ExternalMembershipDisabled):
            convert_membership_type(
                membership=self.membership,
                new_type="external",
                actor=self.owner,
                reason="client onboarding",
            )
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.membership_type, MembershipType.INTERNAL)
        self.assertEqual(self.membership.authorization_version, version)
        self.assertEqual(MembershipTransition.objects.count(), 0)
        self.project_assignment.refresh_from_db()
        self.team_assignment.refresh_from_db()
        self.assertTrue(self.project_assignment.is_active)
        self.assertTrue(self.team_assignment.is_active)

    def test_internal_to_external_revokes_and_audits(self):
        with self._enable_gate():
            revoked = convert_membership_type(
                membership=self.membership,
                new_type="external",
                actor=self.owner,
                reason="became a client",
            )
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.membership_type, MembershipType.EXTERNAL)
        self.assertIsNone(self.membership.organization_role_id)
        self.assertIsNone(self.membership.legacy_role)
        self.assertEqual(self.membership.authorization_version, 1)
        self.assertIn(str(self.project_assignment.pk), revoked["project_memberships"])
        self.assertIn(str(self.team_assignment.pk), revoked["team_memberships"])
        self.project_assignment.refresh_from_db()
        self.team_assignment.refresh_from_db()
        self.assertFalse(self.project_assignment.is_active)
        self.assertFalse(self.team_assignment.is_active)

        transition = MembershipTransition.objects.get()
        self.assertEqual(transition.previous_type, MembershipType.INTERNAL)
        self.assertEqual(transition.new_type, MembershipType.EXTERNAL)
        self.assertIsNone(transition.granted_role_id)
        self.assertEqual(transition.actor, self.owner)
        self.assertEqual(transition.reason, "became a client")
        self.assertEqual(
            transition.revoked_assignments["project_memberships"],
            [str(self.project_assignment.pk)],
        )

    def test_internal_to_external_with_a_role_is_rejected_before_any_write(self):
        with self._enable_gate(), self.assertRaises(ValidationError) as caught:
            convert_membership_type(
                membership=self.membership,
                new_type="external",
                actor=self.owner,
                reason="client",
                organization_role=_role(self.organization, "member"),
            )
        self.assertEqual(caught.exception.code, "role_not_allowed")
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.membership_type, MembershipType.INTERNAL)
        self.assertEqual(MembershipTransition.objects.count(), 0)

    def test_external_to_internal_requires_a_role(self):
        Membership.objects.filter(pk=self.membership.pk).update(
            membership_type=MembershipType.EXTERNAL,
            organization_role=None,
            legacy_role=None,
        )
        self.membership.refresh_from_db()
        with self.assertRaises(ValidationError) as caught:
            convert_membership_type(
                membership=self.membership,
                new_type="internal",
                actor=self.owner,
                reason="back inside",
            )
        self.assertEqual(caught.exception.code, "role_missing")
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.membership_type, MembershipType.EXTERNAL)
        self.assertIsNone(self.membership.organization_role_id)

    def test_external_to_internal_is_not_gated_and_grants_the_supplied_role(self):
        Membership.objects.filter(pk=self.membership.pk).update(
            membership_type=MembershipType.EXTERNAL,
            organization_role=None,
            legacy_role=None,
        )
        self.membership.refresh_from_db()
        # No gate patch: converting back must always be possible.
        convert_membership_type(
            membership=self.membership,
            new_type="internal",
            actor=self.owner,
            reason="client contract ended",
            organization_role=_role(self.organization, "member"),
        )
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.membership_type, MembershipType.INTERNAL)
        self.assertEqual(self.membership.organization_role.key, "member")
        self.assertEqual(self.membership.authorization_version, 1)
        transition = MembershipTransition.objects.get()
        self.assertEqual(transition.granted_role.key, "member")
        # Never a restore: the historical assignments stay inactive.
        self.project_assignment.refresh_from_db()
        self.team_assignment.refresh_from_db()
        self.assertFalse(self.project_assignment.is_active)
        self.assertFalse(self.team_assignment.is_active)

    def test_external_to_internal_rejects_every_unassignable_role(self):
        stranger = make_user("stranger@example.com")
        other = make_org("Other", stranger)
        Membership.objects.filter(pk=self.membership.pk).update(
            membership_type=MembershipType.EXTERNAL,
            organization_role=None,
            legacy_role=None,
        )
        self.membership.refresh_from_db()

        cases = [
            (
                AccessRole.objects.get(organization__isnull=True, key="member"),
                "template_not_assignable",
            ),
            (_role(other, "member"), "wrong_organization"),
            (_role(self.organization, "project_contributor"), "wrong_scope"),
        ]
        inactive = _role(self.organization, "admin")
        AccessRole.objects.filter(pk=inactive.pk).update(is_active=False)
        cases.append((inactive, "inactive_role"))

        for role, code in cases:
            with self.assertRaises(ValidationError) as caught:
                convert_membership_type(
                    membership=self.membership,
                    new_type="internal",
                    actor=self.owner,
                    reason="retry",
                    organization_role=role,
                )
            self.assertEqual(caught.exception.code, code)
            self.membership.refresh_from_db()
            self.assertEqual(self.membership.membership_type, MembershipType.EXTERNAL)
            self.assertEqual(MembershipTransition.objects.count(), 0)

    def test_unknown_type_is_rejected(self):
        with self.assertRaises(ValidationError) as caught:
            convert_membership_type(
                membership=self.membership,
                new_type="partner",
                actor=self.owner,
                reason="nope",
            )
        self.assertEqual(caught.exception.code, "invalid_membership_type")

    def test_missing_reason_is_rejected(self):
        with self.assertRaises(ValidationError) as caught:
            convert_membership_type(
                membership=self.membership,
                new_type="external",
                actor=self.owner,
                reason="   ",
            )
        self.assertEqual(caught.exception.code, "reason_required")

    def test_actor_without_manage_members_is_refused(self):
        plain = make_user("plain@example.com")
        add_member(self.organization, plain)
        with self.assertRaises(PermissionDenied):
            convert_membership_type(
                membership=self.membership,
                new_type="external",
                actor=plain,
                reason="should not work",
            )

    def test_self_conversion_is_refused(self):
        with self.assertRaises(ValidationError) as caught:
            convert_membership_type(
                membership=self.actor_membership,
                new_type="external",
                actor=self.owner,
                reason="self",
            )
        self.assertEqual(caught.exception.code, "self_transition")

    def test_same_type_is_an_authorized_no_op(self):
        before = self.membership.authorization_version
        result = convert_membership_type(
            membership=self.membership,
            new_type="internal",
            actor=self.owner,
            reason="noop",
        )
        self.assertIsNone(result)
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.authorization_version, before)
        self.assertEqual(MembershipTransition.objects.count(), 0)

    def test_a_failure_inside_the_transaction_rolls_everything_back(self):
        with (
            self._enable_gate(),
            mock.patch.object(
                MembershipTransition.objects,
                "create",
                side_effect=RuntimeError("audit write failed"),
            ),
            self.assertRaises(RuntimeError),
        ):
            convert_membership_type(
                membership=self.membership,
                new_type="external",
                actor=self.owner,
                reason="rollback",
            )
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.membership_type, MembershipType.INTERNAL)
        self.assertIsNotNone(self.membership.organization_role_id)
        self.assertEqual(self.membership.authorization_version, 0)
        self.project_assignment.refresh_from_db()
        self.team_assignment.refresh_from_db()
        self.assertTrue(self.project_assignment.is_active)
        self.assertTrue(self.team_assignment.is_active)
        self.assertEqual(MembershipTransition.objects.count(), 0)

    def test_no_notification_preference_or_transport_row_is_written(self):
        from apps.notifications.models import NotificationPreference

        before = list(NotificationPreference.objects.values_list("pk", flat=True))
        with self._enable_gate():
            convert_membership_type(
                membership=self.membership,
                new_type="external",
                actor=self.owner,
                reason="client",
            )
        self.assertEqual(
            list(NotificationPreference.objects.values_list("pk", flat=True)), before
        )


# ---------------------------------------------------------------------------
# Invitation authority (design §9.7)
# ---------------------------------------------------------------------------


class InvitationAuthorityTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.owner_membership = Membership.objects.get(
            organization=self.organization, user=self.owner
        )

    def _invite(self, email="future@example.com", role=Role.MEMBER, by=None):
        outcome, invitation = add_or_invite_member(
            organization=self.organization,
            email=email,
            role=role,
            invited_by=by or self.owner,
        )
        assert outcome == "invitation"
        return invitation

    def test_creation_requires_manage_members_and_grantability(self):
        plain = make_user("plain@example.com")
        add_member(self.organization, plain)
        with self.assertRaises(PermissionDenied):
            add_or_invite_member(
                organization=self.organization,
                email="x@example.com",
                role=Role.MEMBER,
                invited_by=plain,
            )
        self.assertFalse(Invitation.objects.exists())

        admin = make_user("admin@example.com")
        add_member(self.organization, admin, role=Role.ADMIN)
        with self.assertRaises(ValidationError) as caught:
            add_or_invite_member(
                organization=self.organization,
                email="x@example.com",
                role=Role.OWNER,
                invited_by=admin,
            )
        self.assertIn("ownership", "; ".join(caught.exception.messages).lower())

    def test_accept_creates_an_internal_membership_with_the_inviter_role(self):
        invitation = self._invite(role=Role.ADMIN)
        invitee = make_user("future@example.com")
        session = SessionStore()
        with self.captureOnCommitCallbacks(execute=True):
            membership = invitation.accept(invitee, session=session)
        self.assertEqual(membership.membership_type, MembershipType.INTERNAL)
        self.assertEqual(membership.organization_role.key, "admin")
        self.assertEqual(membership.legacy_role, "admin")
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertEqual(
            session.get("authorization_versions", {}).get(str(self.organization.pk)),
            0,
        )

    def test_accept_reactivates_an_inactive_internal_membership(self):
        # Invited first: `add_or_invite_member` refuses an address that already
        # holds a membership, so the row has to appear after the invitation.
        invitation = self._invite(email="future@example.com", role=Role.ADMIN)
        invitee = make_user("future@example.com")
        existing = add_member(self.organization, invitee, role=Role.MEMBER)
        Membership.objects.filter(pk=existing.pk).update(is_active=False)
        membership = invitation.accept(invitee)
        membership.refresh_from_db()
        self.assertTrue(membership.is_active)
        self.assertEqual(membership.organization_role.key, "admin")

    def test_accept_for_an_active_internal_membership_is_idempotent(self):
        invitation = self._invite(email="future@example.com", role=Role.ADMIN)
        invitee = make_user("future@example.com")
        existing = add_member(self.organization, invitee, role=Role.MEMBER)
        session = SessionStore()
        membership = invitation.accept(invitee, session=session)
        self.assertEqual(membership.pk, existing.pk)
        membership.refresh_from_db()
        # The role is not changed and no session entry is created: nothing about
        # authorization changed.
        self.assertEqual(membership.organization_role.key, "member")
        self.assertEqual(session.get("authorization_versions"), None)

    def test_accept_refuses_an_external_membership_and_does_not_consume(self):
        invitation = self._invite(email="future@example.com")
        invitee = make_user("future@example.com")
        Membership.objects.create(
            organization=self.organization,
            user=invitee,
            membership_type=MembershipType.EXTERNAL,
            organization_role=None,
            legacy_role=None,
            is_active=True,
        )
        with self.assertRaises(ValidationError) as caught:
            invitation.accept(invitee)
        self.assertEqual(caught.exception.code, "membership_external")
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        self.assertTrue(invitation.is_actionable)
        membership = Membership.objects.get(
            organization=self.organization, user=invitee
        )
        self.assertEqual(membership.membership_type, MembershipType.EXTERNAL)
        self.assertIsNone(membership.organization_role_id)
        self.assertEqual(membership.authorization_version, 0)

    def test_accept_refuses_when_the_inviter_lost_manage_members(self):
        invitation = self._invite()
        # Replace the inviter's organization role with the plain member role,
        # which holds no `organization.manage_members`. Written directly because
        # the service would refuse to demote the last owner.
        Membership.objects.filter(pk=self.owner_membership.pk).update(
            organization_role=_role(self.organization, "member"),
            legacy_role="member",
        )
        invitee = make_user("future@example.com")
        with self.assertRaises(ValidationError) as caught:
            invitation.accept(invitee)
        self.assertEqual(caught.exception.code, "inviter_not_permitted")
        self.assertFalse(
            Membership.objects.filter(
                organization=self.organization, user=invitee
            ).exists()
        )
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)

    def test_accept_refuses_when_the_inviter_is_no_longer_a_member(self):
        invitation = self._invite()
        Membership.objects.filter(pk=self.owner_membership.pk).update(is_active=False)
        invitee = make_user("future@example.com")
        with self.assertRaises(ValidationError) as caught:
            invitation.accept(invitee)
        self.assertEqual(caught.exception.code, "inviter_not_member")

    def test_accept_refuses_when_the_inviter_is_missing(self):
        invitation = self._invite()
        Invitation.objects.filter(pk=invitation.pk).update(invited_by=None)
        invitation.refresh_from_db()
        invitee = make_user("future@example.com")
        with self.assertRaises(ValidationError) as caught:
            invitation.accept(invitee)
        self.assertEqual(caught.exception.code, "inviter_missing")

    def test_accept_refuses_a_deactivated_role(self):
        invitation = self._invite(role=Role.ADMIN)
        AccessRole.objects.filter(organization=self.organization, key="admin").update(
            is_active=False
        )
        invitee = make_user("future@example.com")
        with self.assertRaises(ValidationError) as caught:
            invitation.accept(invitee)
        self.assertEqual(caught.exception.code, "role_not_assignable")
        self.assertFalse(
            Membership.objects.filter(
                organization=self.organization, user=invitee
            ).exists()
        )

    def test_a_token_holder_cannot_substitute_their_own_authority(self):
        """An invitee who is an administrator still cannot re-authorize."""
        invitation = self._invite(role=Role.ADMIN)
        Membership.objects.filter(pk=self.owner_membership.pk).update(is_active=False)
        invitee = make_user("future@example.com")
        # The invitee happens to be an owner of the same organization, which must
        # not replace the persisted inviter's authority.
        add_member(self.organization, invitee, role=Role.OWNER)

        with self.assertRaises(ValidationError) as caught:
            invitation.accept(invitee)
        self.assertEqual(caught.exception.code, "inviter_not_member")
        membership = Membership.objects.get(
            organization=self.organization, user=invitee
        )
        self.assertEqual(membership.organization_role.key, "owner")

    def test_a_pre_commit_session_conflict_aborts_the_membership(self):
        invitation = self._invite()
        invitee = make_user("future@example.com")
        session = SessionStore()
        session["authorization_versions"] = {str(self.organization.pk): 0}
        session.save()
        before = dict(session["authorization_versions"])

        with self.assertRaises(AuthorizationVersionConflict):
            invitation.accept(invitee, session=session)

        self.assertFalse(
            Membership.objects.filter(
                organization=self.organization, user=invitee
            ).exists()
        )
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        self.assertTrue(invitation.is_actionable)
        self.assertEqual(session["authorization_versions"], before)

    def test_owner_invitations_are_not_offerable(self):
        from apps.organizations.forms import InvitationForm

        values = {value for value, _label in InvitationForm().fields["role"].choices}
        self.assertEqual(values, {Role.MEMBER, Role.ADMIN})


# ---------------------------------------------------------------------------
# Session authorization-version contract
# ---------------------------------------------------------------------------


class AuthorizationVersionSessionTests(SerializedRollbackTestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.membership = Membership.objects.get(
            organization=self.organization, user=self.owner
        )

    def test_outside_the_membership_transaction_nothing_is_written(self):
        self.assertFalse(connection.in_atomic_block)
        session = SessionStore()
        with self.assertRaises(AuthorizationVersionTransactionRequired):
            add_authorization_version(session, self.membership)
        self.assertIsNone(session.get("authorization_versions"))

    def test_inside_the_transaction_the_entry_appears_only_after_commit(self):
        session = SessionStore()
        with transaction.atomic():
            add_authorization_version(session, self.membership)
            # Registered, not assigned: the in-memory mapping is still untouched.
            self.assertIsNone(session.get("authorization_versions"))
        self.assertEqual(
            session["authorization_versions"], {str(self.organization.pk): 0}
        )

    def test_the_same_membership_cannot_be_scheduled_twice(self):
        """A duplicate schedule is a defect: the second callback refuses.

        Both calls register; the first writes the key after commit, so the second
        finds it present and raises instead of overwriting it.
        """
        session = SessionStore()
        with (
            self.assertRaises(AuthorizationVersionConflict),
            transaction.atomic(),
        ):
            add_authorization_version(session, self.membership)
            add_authorization_version(session, self.membership)
        self.assertEqual(
            session["authorization_versions"], {str(self.organization.pk): 0}
        )

    def test_a_rollback_discards_the_callback(self):
        session = SessionStore()
        with self.assertRaises(RuntimeError), transaction.atomic():
            add_authorization_version(session, self.membership)
            raise RuntimeError("later failure")
        self.assertIsNone(session.get("authorization_versions"))

    def test_a_malformed_mapping_fails_closed(self):
        session = SessionStore()
        session["authorization_versions"] = ["not", "a", "dict"]
        with (
            self.assertRaises(AuthorizationVersionConflict),
            transaction.atomic(),
        ):
            add_authorization_version(session, self.membership)
        self.assertEqual(session["authorization_versions"], ["not", "a", "dict"])

    def test_the_guard_and_the_callback_use_the_same_alias(self):
        from django.db import router

        session = SessionStore()
        with (
            mock.patch("apps.organizations.session.transaction.on_commit") as on_commit,
            transaction.atomic(),
        ):
            add_authorization_version(session, self.membership)
        self.assertEqual(
            on_commit.call_args.kwargs["using"], router.db_for_write(Membership)
        )

    def test_a_boolean_version_is_not_accepted_as_an_integer(self):
        class FakeMembership:
            organization_id = self.organization.pk
            authorization_version = True

        session = SessionStore()
        with (
            self.assertRaises(AuthorizationVersionConflict),
            transaction.atomic(),
        ):
            add_authorization_version(session, FakeMembership())

    def test_establish_rebuilds_the_whole_mapping(self):
        second = make_org("Beta", self.owner)
        session = SessionStore()
        session["authorization_versions"] = {"stale": 99}
        establish_authorization_versions(session, self.owner)
        self.assertEqual(
            set(session["authorization_versions"]),
            {str(self.organization.pk), str(second.pk)},
        )

    def test_establish_excludes_inactive_memberships(self):
        Membership.objects.filter(pk=self.membership.pk).update(is_active=False)
        session = SessionStore()
        establish_authorization_versions(session, self.owner)
        self.assertEqual(session["authorization_versions"], {})

    def test_a_stale_entry_is_never_repaired(self):
        """A bumped database value never rewrites the stored entry."""
        session = SessionStore()
        session["authorization_versions"] = {str(self.organization.pk): 0}
        Membership.objects.filter(pk=self.membership.pk).update(authorization_version=5)
        self.membership.refresh_from_db()
        # The helper sees the existing key and refuses; it does not refresh it.
        with (
            self.assertRaises(AuthorizationVersionConflict),
            transaction.atomic(),
        ):
            add_authorization_version(session, self.membership)
        self.assertEqual(
            session["authorization_versions"], {str(self.organization.pk): 0}
        )

    def test_establish_is_the_only_rebuild(self):
        session = SessionStore()
        session["authorization_versions"] = {str(self.organization.pk): 0}
        Membership.objects.filter(pk=self.membership.pk).update(authorization_version=3)
        establish_authorization_versions(session, self.owner)
        self.assertEqual(
            session["authorization_versions"], {str(self.organization.pk): 3}
        )


# ---------------------------------------------------------------------------
# External rollout gate
# ---------------------------------------------------------------------------


class ExternalRolloutGateTests(TestCase):
    def test_ships_disabled_by_default(self):
        self.assertFalse(external_membership_enabled())
        with self.assertRaises(ExternalMembershipDisabled):
            require_external_rollout(new_type="external")

    def test_internal_transitions_are_never_gated(self):
        require_external_rollout(new_type="internal")

    @override_settings(EXTERNAL_MEMBERSHIP_ROLLOUT=True)
    def test_a_boolean_setting_does_not_enable_the_gate(self):
        self.assertFalse(external_membership_enabled())

    @override_settings(EXTERNAL_MEMBERSHIP_ROLLOUT="yes")
    def test_a_non_canonical_string_does_not_enable_the_gate(self):
        self.assertFalse(external_membership_enabled())

    @override_settings(EXTERNAL_MEMBERSHIP_ROLLOUT="enabled")
    def test_a_missing_notification_contract_keeps_the_gate_closed(self):
        # Phase 7 owns `apps.notifications.audience`; it does not exist yet, so
        # even an enabled setting cannot open the gate.
        sys.modules.pop("apps.notifications.audience", None)
        self.assertFalse(external_membership_enabled())

    @override_settings(EXTERNAL_MEMBERSHIP_ROLLOUT="enabled")
    def test_a_matching_contract_enables_the_gate(self):
        module = types.ModuleType("apps.notifications.audience")
        module.NOTIFICATION_CONTRACT_VERSION = EXPECTED_NOTIFICATION_CONTRACT
        with mock.patch.dict(sys.modules, {"apps.notifications.audience": module}):
            self.assertTrue(external_membership_enabled())

    @override_settings(EXTERNAL_MEMBERSHIP_ROLLOUT="enabled")
    def test_a_contract_mismatch_keeps_the_gate_closed(self):
        module = types.ModuleType("apps.notifications.audience")
        module.NOTIFICATION_CONTRACT_VERSION = EXPECTED_NOTIFICATION_CONTRACT + 1
        with mock.patch.dict(sys.modules, {"apps.notifications.audience": module}):
            self.assertFalse(external_membership_enabled())

    @override_settings(EXTERNAL_MEMBERSHIP_ROLLOUT="enabled")
    def test_a_non_integer_contract_keeps_the_gate_closed(self):
        module = types.ModuleType("apps.notifications.audience")
        module.NOTIFICATION_CONTRACT_VERSION = str(EXPECTED_NOTIFICATION_CONTRACT)
        with mock.patch.dict(sys.modules, {"apps.notifications.audience": module}):
            self.assertFalse(external_membership_enabled())

    def test_the_gate_is_read_per_call(self):
        self.assertFalse(external_membership_enabled())
        module = types.ModuleType("apps.notifications.audience")
        module.NOTIFICATION_CONTRACT_VERSION = EXPECTED_NOTIFICATION_CONTRACT
        with (
            mock.patch.dict(sys.modules, {"apps.notifications.audience": module}),
            override_settings(EXTERNAL_MEMBERSHIP_ROLLOUT="enabled"),
        ):
            self.assertTrue(external_membership_enabled())
        self.assertFalse(external_membership_enabled())

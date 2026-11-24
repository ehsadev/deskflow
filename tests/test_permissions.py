"""Phase 6 step 1 — the authorization core (design §8.1, §12).

Every test calls the canonical predicate (``can()``) or the admission and
permission-set helpers directly, never a view or a service, so a green view test
cannot hide a defect in the resolver. The cases are the eight steps of design
§12 and the admission rules of §8.1, including the direct ``can()`` regression
scenarios that §12 names.
"""

from __future__ import annotations

from django.http import HttpRequest
from django.test import TestCase

from apps.access.catalog import (
    EXTERNAL_PERMISSION_ALLOWLIST,
    INTERNAL_ONLY_PERMISSIONS,
    PERMISSION_CODES,
    PERMISSIONS,
)
from apps.access.models import Role, RolePermission
from apps.organizations.models import Membership, MembershipType, Organization
from apps.organizations.permissions import (
    Context,
    admitted,
    can,
    has_permission,
    permissions_for,
    project_perms,
    team_perms,
)
from apps.projects.models import Project, ProjectMembership, ProjectTeam
from apps.teams.models import TeamMembership

from .factories import (
    add_member,
    add_project_member,
    add_team_member,
    connect_team,
    make_org,
    make_project,
    make_task,
    make_team,
    make_user,
    organization_role,
)

#: Transcribed from design §12 step 3, kept literal so the test fails if the
#: catalog rules drift from the design. A shared constant would hide that.
EXPECTED_INTERNAL_ONLY = frozenset(
    {
        "organization.view",
        "organization.update",
        "organization.deactivate",
        "organization.view_members",
        "organization.manage_members",
        "organization.manage_roles",
        "organization.transfer_ownership",
        "organization.manage_teams",
        "organization.manage_projects",
        "organization.access_all_projects",
        "organization.access_all_teams",
        "project.manage_members",
        "project.manage_teams",
        "task.assign",
        "report.view",
        "report.export",
        "visibility.publish",
        "visibility.unpublish",
        "team.view",
        "team.update",
        "team.manage_members",
        "team.delete",
    }
)

#: The codes the design classifies as neither internal-only nor client-safe.
#: They are refused for an external member by the allowlist, not by step 3.
EXPECTED_UNCLASSIFIED = frozenset(
    {
        "project.view_members",
        "project.update",
        "project.change_status",
        "task.create",
        "task.update",
        "task.change_status",
        "task.change_priority",
        "task.delete",
        "comment.create",
        "comment.manage",
    }
)


# --- Builders ----------------------------------------------------------------


def request_context(user, organization, *, membership):
    """``permissions_for()`` over a request shaped like the middleware's output.

    The session holds the current version for that organization, which is what a
    real sign-in writes; the resolver's staleness gate is exercised directly in
    ``tests/test_authorization_versions.py`` rather than being disabled here.
    """
    request = HttpRequest()
    request.user = user
    request.organization = organization
    request.membership = membership
    request.session = {}
    if membership is not None and organization is not None:
        request.session["authorization_versions"] = {
            str(organization.pk): membership.authorization_version
        }
    return permissions_for(request)


def membership_of(user, organization):
    return Membership.objects.filter(user=user, organization=organization).first()


def make_external(organization, user):
    """An external membership directly: no organization role, by construction."""
    return Membership.objects.create(
        organization=organization,
        user=user,
        membership_type=MembershipType.EXTERNAL,
        organization_role=None,
        legacy_role=None,
        is_active=True,
    )


def custom_role(organization, key, scope_type, codes):
    role = Role.objects.create(
        organization=organization,
        key=key,
        name=key,
        scope_type=scope_type,
        is_system=False,
    )
    RolePermission.objects.bulk_create(
        [RolePermission(role=role, permission_id=code) for code in codes]
    )
    return role


class InternalOnlyClassificationTests(TestCase):
    """``INTERNAL_ONLY_PERMISSIONS`` is the design's list, derived and pinned."""

    def test_classification_matches_the_design(self):
        self.assertEqual(INTERNAL_ONLY_PERMISSIONS, EXPECTED_INTERNAL_ONLY)

    def test_every_classified_code_exists_in_the_catalog(self):
        self.assertEqual(INTERNAL_ONLY_PERMISSIONS - set(PERMISSION_CODES), set())

    def test_classification_never_overlaps_the_external_allowlist(self):
        # A code in both would be denied by step 3 and allowed by step 6.
        self.assertEqual(
            INTERNAL_ONLY_PERMISSIONS & EXTERNAL_PERMISSION_ALLOWLIST, frozenset()
        )

    def test_the_remaining_catalog_codes_are_the_unclassified_ones(self):
        remainder = (
            set(PERMISSION_CODES)
            - INTERNAL_ONLY_PERMISSIONS
            - EXTERNAL_PERMISSION_ALLOWLIST
        )
        self.assertEqual(remainder, EXPECTED_UNCLASSIFIED)

    def test_every_organization_and_team_scoped_code_is_internal_only(self):
        for code, _description, _category, scope_type in PERMISSIONS:
            if scope_type in {"organization", "team"}:
                self.assertIn(code, INTERNAL_ONLY_PERMISSIONS, code)

    def test_report_and_visibility_codes_are_internal_only(self):
        for code, _description, category, _scope_type in PERMISSIONS:
            if category in {"report", "visibility"}:
                self.assertIn(code, INTERNAL_ONLY_PERMISSIONS, code)

    def test_project_codes_outside_the_design_list_are_not_classified(self):
        # Proves the set is not "everything an external member may not hold":
        # these are refused by the allowlist, which is a different rule.
        for code in ("project.update", "task.create", "comment.create"):
            self.assertNotIn(code, INTERNAL_ONLY_PERMISSIONS, code)


class ContextResolutionTests(TestCase):
    """Design §12 ``resolve``: one context, or a fail-closed ``None``."""

    def setUp(self):
        self.owner = make_user("resolve-owner@example.com")
        self.member = make_user("resolve-member@example.com")
        self.organization = make_org("Resolvable", self.owner)
        add_member(self.organization, self.member)

    def test_a_valid_internal_membership_yields_its_roles_permission_set(self):
        membership = membership_of(self.member, self.organization)
        ctx = request_context(self.member, self.organization, membership=membership)
        self.assertIsInstance(ctx, Context)
        self.assertEqual(
            ctx.org_perms, frozenset({"organization.view", "organization.view_members"})
        )
        self.assertEqual(ctx.user, self.member)
        self.assertEqual(ctx.organization, self.organization)
        self.assertEqual(ctx.membership, membership)

    def test_a_non_request_has_no_authorization_state(self):
        self.assertIsNone(permissions_for(object()))

    def test_a_request_without_middleware_state_is_denied(self):
        self.assertIsNone(permissions_for(HttpRequest()))

    def test_a_missing_membership_is_denied(self):
        stranger = make_user("resolve-stranger@example.com")
        self.assertIsNone(request_context(stranger, self.organization, membership=None))

    def test_another_users_membership_is_denied(self):
        stranger = make_user("resolve-other@example.com")
        ctx = request_context(
            stranger,
            self.organization,
            membership=membership_of(self.member, self.organization),
        )
        self.assertIsNone(ctx)

    def test_membership_of_another_tenant_is_denied(self):
        other_owner = make_user("resolve-foreign@example.com")
        other = make_org("Resolve foreign", other_owner)
        ctx = request_context(
            self.member,
            self.organization,
            membership=membership_of(other_owner, other),
        )
        self.assertIsNone(ctx)

    def test_an_inactive_membership_is_denied(self):
        membership = membership_of(self.member, self.organization)
        Membership.objects.filter(pk=membership.pk).update(is_active=False)
        membership.refresh_from_db()
        self.assertIsNone(
            request_context(self.member, self.organization, membership=membership)
        )

    def test_an_inactive_organization_is_denied(self):
        membership = membership_of(self.member, self.organization)
        Organization.objects.filter(pk=self.organization.pk).update(is_active=False)
        organization = Organization.objects.get(pk=self.organization.pk)
        self.assertIsNone(
            request_context(self.member, organization, membership=membership)
        )

    def test_an_inactive_user_is_denied(self):
        membership = membership_of(self.member, self.organization)
        self.member.is_active = False
        self.assertIsNone(
            request_context(self.member, self.organization, membership=membership)
        )

    def test_a_deactivated_role_grants_an_empty_set(self):
        role = organization_role(self.organization, "member")
        Role.objects.filter(pk=role.pk).update(is_active=False)
        ctx = request_context(
            self.member,
            self.organization,
            membership=membership_of(self.member, self.organization),
        )
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx.org_perms, frozenset())

    def test_a_global_template_on_a_membership_grants_nothing(self):
        template = Role.objects.get(organization__isnull=True, key="owner")
        Membership.objects.filter(
            pk=membership_of(self.member, self.organization).pk
        ).update(organization_role=template)
        ctx = request_context(
            self.member,
            self.organization,
            membership=membership_of(self.member, self.organization),
        )
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx.org_perms, frozenset())

    def test_an_external_membership_resolves_with_no_organization_permissions(self):
        external = make_user("resolve-client@example.com")
        membership = make_external(self.organization, external)
        ctx = request_context(external, self.organization, membership=membership)
        self.assertIsInstance(ctx, Context)
        self.assertEqual(ctx.org_perms, frozenset())


class AdmissionTests(TestCase):
    """Design §8.1 ``ADMITTED``: a membership row, or the access_all_* grant."""

    def setUp(self):
        self.owner = make_user("admit-owner@example.com")
        self.member = make_user("admit-member@example.com")
        self.team_member = make_user("admit-team@example.com")
        self.organization = make_org("Admissions", self.owner)
        add_member(self.organization, self.member)
        add_member(self.organization, self.team_member)
        self.project = make_project(self.organization, self.owner, name="Admit project")
        self.team = make_team(self.organization, name="Admit team", creator=self.owner)
        connect_team(self.project, self.team)

    def context(self, user):
        return request_context(
            user, self.organization, membership=membership_of(user, self.organization)
        )

    def test_an_explicit_project_membership_admits(self):
        add_project_member(self.project, self.member)
        self.assertTrue(admitted(self.context(self.member), self.project))

    def test_organization_membership_alone_does_not_admit(self):
        self.assertFalse(admitted(self.context(self.member), self.project))

    def test_team_membership_alone_does_not_admit_a_project(self):
        add_team_member(self.team, self.team_member)
        ctx = self.context(self.team_member)
        self.assertTrue(admitted(ctx, self.team))
        self.assertFalse(admitted(ctx, self.project))

    def test_the_project_team_link_is_not_an_admission_shortcut(self):
        self.assertTrue(
            ProjectTeam.objects.filter(project=self.project, team=self.team).exists()
        )
        self.assertFalse(admitted(self.context(self.member), self.project))

    def test_access_all_projects_admits_without_a_project_row(self):
        ctx = self.context(self.owner)
        self.assertFalse(
            ProjectMembership.objects.filter(
                project=self.project, user=self.owner
            ).exists()
        )
        self.assertTrue(admitted(ctx, self.project))

    def test_access_all_teams_admits_without_a_team_row(self):
        self.assertFalse(
            TeamMembership.objects.filter(team=self.team, user=self.owner).exists()
        )
        self.assertTrue(admitted(self.context(self.owner), self.team))

    def test_an_inactive_project_membership_does_not_admit(self):
        assignment = add_project_member(self.project, self.member)
        self.assertTrue(admitted(self.context(self.member), self.project))
        ProjectMembership.objects.filter(pk=assignment.pk).update(is_active=False)
        self.assertFalse(admitted(self.context(self.member), self.project))

    def test_a_project_from_another_tenant_never_admits(self):
        other_owner = make_user("admit-foreign-owner@example.com")
        other = make_org("Admissions foreign", other_owner)
        foreign_project = make_project(other, other_owner, name="Foreign")
        add_project_member(foreign_project, self.owner)
        # Even with a row in the foreign project, the owner's context is org A.
        self.assertFalse(admitted(self.context(self.owner), foreign_project))

    def test_an_unsaved_or_unrelated_scope_is_refused(self):
        ctx = self.context(self.owner)
        self.assertFalse(admitted(ctx, None))
        self.assertFalse(admitted(ctx, Project(name="Unsaved")))
        self.assertFalse(admitted(ctx, object()))
        self.assertFalse(admitted(None, self.project))


class ScopedAdmissionGateTests(TestCase):
    """Admission precedes the action permission at project and team scope.

    Design §5.4: scope *reach* lets an organization role hold project- and
    team-scoped codes, but "reach alone does not open a project". §8.1 makes
    admission a separate gate evaluated before any permission. Each test below
    asserts admission and action independently, so restoring the old
    ``code in org_perms or ...`` shortcut fails here while every administrator
    test that relies on ``access_all_*`` keeps passing.
    """

    def setUp(self):
        self.owner = make_user("gate-owner@example.com")
        self.member = make_user("gate-member@example.com")
        self.external = make_user("gate-client@example.com")
        self.organization = make_org("Admission gates", self.owner)
        add_member(self.organization, self.member)
        self.project = make_project(self.organization, self.owner, name="Gate project")
        self.team = make_team(self.organization, name="Gate team", creator=self.owner)
        connect_team(self.project, self.team)

    def context(self, user):
        return request_context(
            user, self.organization, membership=membership_of(user, self.organization)
        )

    def grant_organization_role(self, user, key, codes):
        """Replace the user's organization role, bypassing the write services."""
        role = custom_role(self.organization, key, "organization", codes)
        Membership.objects.filter(pk=membership_of(user, self.organization).pk).update(
            organization_role=role
        )
        return role

    # -- project scope --------------------------------------------------------

    def test_project_reach_without_admission_does_not_open_the_project(self):
        self.grant_organization_role(self.member, "project_viewer", ["project.view"])
        ctx = self.context(self.member)
        self.assertIn("project.view", ctx.org_perms)
        self.assertFalse(admitted(ctx, self.project))
        self.assertEqual(project_perms(ctx, self.project), frozenset())
        self.assertFalse(can(ctx, "project.view", project=self.project))
        self.assertFalse(can(ctx, "task.view", project=self.project))
        self.assertEqual(ProjectMembership.objects.filter(user=self.member).count(), 0)

    def test_the_project_action_is_granted_only_after_a_project_row_admits(self):
        # The row carries no ``project.view``, so the allow can only come from
        # the organization role — and only once admission has passed.
        self.grant_organization_role(
            self.member, "project_viewer_gated", ["project.view"]
        )
        task_only = custom_role(
            self.organization, "project_tasks_only", "project", ["task.view"]
        )
        self.assertFalse(
            can(self.context(self.member), "project.view", project=self.project)
        )

        ProjectMembership.objects.create(
            project=self.project, user=self.member, role=task_only, is_active=True
        )
        ctx = self.context(self.member)
        self.assertTrue(admitted(ctx, self.project))
        self.assertEqual(project_perms(ctx, self.project), frozenset({"task.view"}))
        self.assertTrue(can(ctx, "project.view", project=self.project))
        self.assertFalse(can(ctx, "task.update", project=self.project))

    def test_organization_admission_does_not_invent_action_permissions(self):
        self.grant_organization_role(
            self.member,
            "project_admin",
            ["organization.access_all_projects", "project.view"],
        )
        ctx = self.context(self.member)
        self.assertFalse(
            ProjectMembership.objects.filter(
                project=self.project, user=self.member
            ).exists()
        )
        self.assertTrue(admitted(ctx, self.project))
        self.assertTrue(can(ctx, "project.view", project=self.project))
        # Admission is not a grant: only the codes the role actually holds pass.
        self.assertFalse(can(ctx, "task.update", project=self.project))
        self.assertFalse(can(ctx, "project.manage_members", project=self.project))
        self.assertFalse(can(ctx, "visibility.publish", project=self.project))

    # -- team scope -----------------------------------------------------------

    def test_team_reach_without_admission_does_not_open_the_team(self):
        self.grant_organization_role(self.member, "team_viewer", ["team.view"])
        ctx = self.context(self.member)
        self.assertIn("team.view", ctx.org_perms)
        self.assertFalse(admitted(ctx, self.team))
        self.assertEqual(team_perms(ctx, self.team), frozenset())
        self.assertFalse(can(ctx, "team.view", team=self.team))
        self.assertEqual(TeamMembership.objects.filter(user=self.member).count(), 0)

    def test_the_team_action_is_granted_only_after_a_team_row_admits(self):
        self.grant_organization_role(self.member, "team_viewer_gated", ["team.view"])
        # An empty team role: admission comes from the row, the action from the
        # organization role, so neither can be mistaken for the other.
        silent = custom_role(self.organization, "team_admission_only", "team", [])
        self.assertFalse(can(self.context(self.member), "team.view", team=self.team))

        TeamMembership.objects.create(
            team=self.team, user=self.member, role=silent, is_active=True
        )
        ctx = self.context(self.member)
        self.assertTrue(admitted(ctx, self.team))
        self.assertEqual(team_perms(ctx, self.team), frozenset())
        self.assertTrue(can(ctx, "team.view", team=self.team))
        self.assertFalse(can(ctx, "team.delete", team=self.team))

    def test_access_all_teams_admits_without_a_team_membership(self):
        self.grant_organization_role(
            self.member,
            "team_admin",
            ["organization.access_all_teams", "team.view"],
        )
        ctx = self.context(self.member)
        self.assertFalse(
            TeamMembership.objects.filter(team=self.team, user=self.member).exists()
        )
        self.assertTrue(admitted(ctx, self.team))
        self.assertTrue(can(ctx, "team.view", team=self.team))
        self.assertFalse(can(ctx, "team.manage_members", team=self.team))

    def test_an_external_member_is_never_admitted_to_a_team(self):
        # Written directly on purpose: no service produces this row for an
        # external member (design §5.7), so the resolver must ignore it.
        make_external(self.organization, self.external)
        TeamMembership.objects.create(
            team=self.team,
            user=self.external,
            role=organization_role(self.organization, "team_manager"),
            is_active=True,
        )
        ctx = self.context(self.external)
        self.assertFalse(admitted(ctx, self.team))
        self.assertEqual(team_perms(ctx, self.team), frozenset())
        self.assertFalse(can(ctx, "team.view", team=self.team))
        self.assertFalse(can(ctx, "team.manage_members", team=self.team))


class CanPredicateTests(TestCase):
    """Design §12: the canonical predicate and its eight gates."""

    def setUp(self):
        self.owner = make_user("can-owner@example.com")
        self.admin = make_user("can-admin@example.com")
        self.member = make_user("can-member@example.com")
        self.contributor = make_user("can-contributor@example.com")
        self.organization = make_org("Permissions", self.owner)
        add_member(self.organization, self.admin, role="admin")
        add_member(self.organization, self.member)
        add_member(self.organization, self.contributor)
        self.project = make_project(self.organization, self.owner, name="Perm project")
        self.team = make_team(self.organization, name="Perm team", creator=self.owner)
        connect_team(self.project, self.team)
        self.task = make_task(self.organization, self.project, self.owner)

    def context(self, user):
        return request_context(
            user, self.organization, membership=membership_of(user, self.organization)
        )

    # -- organization scope ---------------------------------------------------

    def test_organization_permissions_come_from_the_organization_role(self):
        member = self.context(self.member)
        self.assertTrue(can(member, "organization.view"))
        self.assertFalse(can(member, "organization.manage_members"))
        self.assertTrue(can(self.context(self.owner), "organization.manage_members"))

    def test_an_unknown_or_unhashable_code_is_denied(self):
        member = self.context(self.member)
        self.assertFalse(can(member, "organization.nonexistent"))
        self.assertFalse(can(member, "organization"))
        self.assertFalse(can(member, None))
        self.assertFalse(can(member, ["organization.view"]))

    def test_an_organization_code_refuses_a_scope_object(self):
        member = self.context(self.member)
        self.assertFalse(can(member, "organization.view", project=self.project))
        self.assertFalse(can(member, "organization.view", team=self.team))

    # -- project admission and permission ------------------------------------

    def test_project_admission_with_the_requested_action_permission(self):
        add_project_member(self.project, self.contributor)
        ctx = self.context(self.contributor)
        self.assertTrue(can(ctx, "project.view", project=self.project))
        self.assertTrue(can(ctx, "task.update", project=self.project))

    def test_project_admission_without_the_action_permission(self):
        role = custom_role(
            self.organization, "read_only_project", "project", ["project.view"]
        )
        ProjectMembership.objects.create(
            project=self.project, user=self.contributor, role=role, is_active=True
        )
        ctx = self.context(self.contributor)
        self.assertTrue(admitted(ctx, self.project))
        self.assertTrue(can(ctx, "project.view", project=self.project))
        self.assertFalse(can(ctx, "task.update", project=self.project))

    def test_a_permission_never_creates_admission(self):
        # A team role grants no project right, and a project role cannot exist
        # without the row that admits. Organization membership is inert here.
        add_team_member(self.team, self.member, role="team_manager")
        ctx = self.context(self.member)
        self.assertTrue(can(ctx, "team.update", team=self.team))
        self.assertFalse(can(ctx, "task.view", project=self.project))
        self.assertFalse(can(ctx, "project.view", project=self.project))
        self.assertEqual(ProjectMembership.objects.filter(user=self.member).count(), 0)

    def test_organization_admission_still_requires_the_action_permission(self):
        ctx = self.context(self.admin)
        self.assertTrue(admitted(ctx, self.project))
        self.assertTrue(can(ctx, "project.view", project=self.project))
        self.assertTrue(can(ctx, "task.view", project=self.project))
        # The admin preset grants no task write, and admission does not invent it.
        self.assertFalse(can(ctx, "task.update", project=self.project))

    def test_admission_without_any_action_permission_is_inert(self):
        role = custom_role(
            self.organization,
            "blanket_only",
            "organization",
            ["organization.access_all_projects"],
        )
        Membership.objects.filter(
            pk=membership_of(self.member, self.organization).pk
        ).update(organization_role=role)
        ctx = self.context(self.member)
        self.assertTrue(admitted(ctx, self.project))
        self.assertFalse(can(ctx, "project.view", project=self.project))

    def test_a_missing_project_context_is_denied(self):
        owner = self.context(self.owner)
        self.assertFalse(can(owner, "project.view"))
        self.assertFalse(can(owner, "project.view", project=Project(name="Unsaved")))

    def test_scope_arguments_are_exclusive(self):
        owner = self.context(self.owner)
        self.assertFalse(
            can(owner, "project.view", project=self.project, team=self.team)
        )
        self.assertFalse(can(owner, "team.view", team=self.team, project=self.project))

    # -- tenant boundary ------------------------------------------------------

    def test_a_project_or_team_from_another_tenant_is_denied(self):
        other_owner = make_user("can-foreign@example.com")
        other = make_org("Permissions foreign", other_owner)
        foreign_project = make_project(other, other_owner, name="Foreign")
        foreign_team = make_team(other, name="Foreign team", creator=other_owner)
        owner = self.context(self.owner)  # holds access_all_* in its own tenant
        self.assertFalse(can(owner, "project.view", project=foreign_project))
        self.assertFalse(can(owner, "team.view", team=foreign_team))
        self.assertEqual(project_perms(owner, foreign_project), frozenset())
        self.assertEqual(team_perms(owner, foreign_team), frozenset())

    # -- object proof ---------------------------------------------------------

    def test_an_object_from_another_project_is_denied(self):
        add_project_member(self.project, self.contributor)
        second = make_project(self.organization, self.owner, name="Other project")
        connect_team(second, self.team)
        other_task = make_task(self.organization, second, self.owner, title="Elsewhere")
        ctx = self.context(self.contributor)
        self.assertTrue(can(ctx, "task.update", project=self.project, obj=self.task))
        self.assertFalse(can(ctx, "task.update", project=self.project, obj=other_task))

    def test_an_object_from_another_team_is_denied_even_for_an_admin(self):
        second = make_team(self.organization, name="Second team", creator=self.owner)
        connect_team(self.project, second)
        other_task = make_task(
            self.organization, self.project, self.owner, team=second, title="Second"
        )
        owner = self.context(self.owner)  # holds organization.access_all_teams
        self.assertTrue(can(owner, "team.view", team=self.team, obj=self.task))
        self.assertFalse(can(owner, "team.view", team=self.team, obj=other_task))
        self.assertTrue(can(owner, "team.view", team=second, obj=other_task))

    def test_an_object_from_another_organization_is_denied(self):
        other_owner = make_user("can-obj-foreign@example.com")
        other = make_org("Permissions object foreign", other_owner)
        foreign_project = make_project(other, other_owner, name="Foreign")
        foreign_task = make_task(other, foreign_project, other_owner)
        owner = self.context(self.owner)
        self.assertFalse(
            can(owner, "task.view", project=self.project, obj=foreign_task)
        )

    # -- team scope -----------------------------------------------------------

    def test_team_permissions_come_from_the_team_role(self):
        add_team_member(self.team, self.member, role="team_manager")
        ctx = self.context(self.member)
        self.assertTrue(can(ctx, "team.view", team=self.team))
        self.assertTrue(can(ctx, "team.manage_members", team=self.team))
        self.assertFalse(can(ctx, "team.delete", team=self.team))

    def test_a_team_role_grants_nothing_outside_the_team(self):
        add_team_member(self.team, self.member, role="team_manager")
        ctx = self.context(self.member)
        self.assertEqual(project_perms(ctx, self.project), frozenset())
        self.assertEqual(team_perms(ctx, self.team) & {"task.view"}, set())
        self.assertFalse(can(ctx, "task.view", project=self.project))
        self.assertFalse(can(ctx, "project.view", project=self.project))

    # -- unusable role data ---------------------------------------------------

    def test_a_deactivated_project_role_admits_but_grants_nothing(self):
        assignment = add_project_member(self.project, self.contributor)
        Role.objects.filter(pk=assignment.role_id).update(is_active=False)
        ctx = self.context(self.contributor)
        self.assertTrue(admitted(ctx, self.project))
        self.assertEqual(project_perms(ctx, self.project), frozenset())
        self.assertFalse(can(ctx, "project.view", project=self.project))

    def test_a_template_project_role_grants_nothing(self):
        template = Role.objects.get(organization__isnull=True, key="project_lead")
        ProjectMembership.objects.create(
            project=self.project, user=self.contributor, role=template, is_active=True
        )
        ctx = self.context(self.contributor)
        self.assertTrue(admitted(ctx, self.project))
        self.assertEqual(project_perms(ctx, self.project), frozenset())

    def test_a_deactivated_organization_role_denies_everything(self):
        Role.objects.filter(
            pk=organization_role(self.organization, "member").pk
        ).update(is_active=False)
        member = self.context(self.member)
        self.assertFalse(can(member, "organization.view"))

    # -- invalid context ------------------------------------------------------

    def test_an_invalid_context_is_denied_without_raising(self):
        for ctx in (None, object(), {}, "ctx", 0):
            self.assertFalse(can(ctx, "organization.view"), repr(ctx))
        self.assertFalse(
            can(
                Context(self.owner, self.organization, None, frozenset()),
                "organization.view",
            )
        )

    def test_a_foreign_membership_in_a_hand_built_context_is_denied(self):
        other_owner = make_user("can-hand-built@example.com")
        other = make_org("Hand built foreign", other_owner)
        foreign_membership = membership_of(other_owner, other)
        ctx = Context(
            user=self.member,
            organization=self.organization,
            membership=foreign_membership,
            org_perms=frozenset({"organization.view"}),
        )
        self.assertFalse(can(ctx, "organization.view"))
        self.assertFalse(admitted(ctx, self.project))


class ExternalMembershipTests(TestCase):
    """Requirements 2.2: an external membership is confined by design."""

    def setUp(self):
        self.owner = make_user("ext-owner@example.com")
        self.external = make_user("ext-client@example.com")
        self.writer = make_user("ext-writer@example.com")
        self.organization = make_org("External", self.owner)
        self.project = make_project(self.organization, self.owner, name="Client work")
        self.team = make_team(self.organization, name="Client team", creator=self.owner)
        connect_team(self.project, self.team)
        self.membership = make_external(self.organization, self.external)
        make_external(self.organization, self.writer)

    def context(self, user):
        return request_context(
            user, self.organization, membership=membership_of(user, self.organization)
        )

    def test_an_external_member_reads_an_admitted_project_read_only(self):
        add_project_member(self.project, self.external, role="observer")
        ctx = self.context(self.external)
        self.assertTrue(can(ctx, "project.view", project=self.project))
        self.assertTrue(can(ctx, "task.view", project=self.project))
        self.assertFalse(can(ctx, "project.update", project=self.project))

    def test_the_allowlist_confines_a_mis_assigned_write_role(self):
        # Bypasses the service on purpose: the read path must not trust the
        # write path's validation.
        add_project_member(self.project, self.writer, role="project_contributor")
        ctx = self.context(self.writer)
        self.assertTrue(admitted(ctx, self.project))
        self.assertEqual(
            project_perms(ctx, self.project), EXTERNAL_PERMISSION_ALLOWLIST
        )
        self.assertFalse(can(ctx, "task.update", project=self.project))
        self.assertFalse(can(ctx, "comment.create", project=self.project))

    def test_internal_only_codes_are_denied_to_an_external_member(self):
        role = custom_role(
            self.organization,
            "client_publisher",
            "project",
            ["project.view", "visibility.publish", "task.assign"],
        )
        ProjectMembership.objects.create(
            project=self.project, user=self.external, role=role, is_active=True
        )
        ctx = self.context(self.external)
        self.assertTrue(can(ctx, "project.view", project=self.project))
        self.assertFalse(can(ctx, "visibility.publish", project=self.project))
        self.assertFalse(can(ctx, "task.assign", project=self.project))

    def test_an_external_member_holds_no_organization_permission(self):
        ctx = self.context(self.external)
        self.assertFalse(can(ctx, "organization.view"))
        self.assertFalse(can(ctx, "organization.manage_members"))

    def test_a_team_assignment_grants_an_external_member_nothing(self):
        # Not representable through the services; written directly to prove the
        # resolver ignores it rather than relying on the writer.
        TeamMembership.objects.create(
            team=self.team,
            user=self.external,
            role=organization_role(self.organization, "team_manager"),
            is_active=True,
        )
        ctx = self.context(self.external)
        # A malformed row must not become an admission path (design §5.7):
        # external memberships are refused on Team scope before the lookup.
        self.assertFalse(admitted(ctx, self.team))
        self.assertEqual(team_perms(ctx, self.team), frozenset())
        self.assertFalse(can(ctx, "team.view", team=self.team))

    def test_an_external_member_is_never_admitted_without_a_row(self):
        ctx = self.context(self.external)
        self.assertFalse(admitted(ctx, self.project))
        self.assertFalse(can(ctx, "project.view", project=self.project))


class HasPermissionAdapterTests(TestCase):
    """The design-signature adapter must answer exactly like ``can()``."""

    def setUp(self):
        self.owner = make_user("adapter-owner@example.com")
        self.member = make_user("adapter-member@example.com")
        self.organization = make_org("Adapter", self.owner)
        add_member(self.organization, self.member)
        self.project = make_project(self.organization, self.owner, name="Adapter")

    def test_the_adapter_agrees_with_the_predicate(self):
        self.assertTrue(
            has_permission(self.member, "organization.view", self.organization)
        )
        self.assertFalse(
            has_permission(
                self.member, "organization.manage_members", self.organization
            )
        )
        self.assertFalse(
            has_permission(
                self.member, "task.view", self.organization, project=self.project
            )
        )
        self.assertTrue(
            has_permission(
                self.owner, "task.view", self.organization, project=self.project
            )
        )

    def test_the_adapter_fails_closed(self):
        self.assertFalse(has_permission(None, "organization.view", self.organization))
        self.assertFalse(has_permission(self.member, "organization.view", None))
        self.assertFalse(
            has_permission(
                self.member, "organization.view", Organization(name="Unsaved")
            )
        )

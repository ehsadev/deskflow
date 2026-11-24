"""Phase 6 — the shared authorization integration layer (migration plan §8.2).

The gate is the only place the mode switch is honoured, so these tests pin the
three modes, the legacy predicates the conversion replaces, the decorator's
tenant behaviour and the DRF permission class. The enforcement-mode view tests
live with the views they convert.
"""

from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.access.integration import (
    ADMIN,
    ADMIN_OR_TEAM_MANAGER,
    MEMBER,
    OWNER,
    TEMPLATE_CODES,
    decision,
    legacy_decision,
    new_decision,
    permission_map,
    permission_required,
)
from apps.access.mode import ENFORCE, LEGACY, SHADOW, access_control_mode
from apps.api.permissions import HasPermission
from apps.organizations.models import Membership
from apps.organizations.permissions import permissions_for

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
)


def attach_session(request, membership):
    request.session = {}
    if membership is not None:
        request.session["authorization_versions"] = {
            str(membership.organization_id): membership.authorization_version
        }
    return request


class ModeTests(TestCase):
    def test_the_default_mode_is_legacy(self):
        self.assertEqual(access_control_mode(), LEGACY)

    @override_settings(ACCESS_CONTROL_MODE="shadow")
    def test_shadow_is_recognized(self):
        self.assertEqual(access_control_mode(), SHADOW)

    @override_settings(ACCESS_CONTROL_MODE=" ENFORCE ")
    def test_enforce_is_recognized_case_insensitively(self):
        self.assertEqual(access_control_mode(), ENFORCE)

    @override_settings(ACCESS_CONTROL_MODE="enforced")
    def test_an_unknown_mode_falls_back_to_legacy(self):
        self.assertEqual(access_control_mode(), LEGACY)

    @override_settings(ACCESS_CONTROL_MODE=1)
    def test_a_non_string_mode_falls_back_to_legacy(self):
        self.assertEqual(access_control_mode(), LEGACY)


class LegacyDecisionTests(TestCase):
    def setUp(self):
        self.owner = make_user("legacy-owner@example.com")
        self.admin = make_user("legacy-admin@example.com")
        self.member = make_user("legacy-member@example.com")
        self.team_manager = make_user("legacy-team-manager@example.com")
        self.organization = make_org("Legacy rules", self.owner)
        add_member(self.organization, self.admin, role="admin")
        add_member(self.organization, self.member)
        add_member(self.organization, self.team_manager)
        self.team = make_team(self.organization, name="Legacy team", creator=self.owner)
        add_team_member(self.team, self.team_manager, role="team_manager")

    def request_for(self, user):
        request = HttpRequest()
        request.user = user
        request.membership = Membership.objects.filter(
            user=user, organization=self.organization
        ).first()
        return attach_session(request, request.membership)

    def test_member_is_the_organization_membership(self):
        self.assertTrue(legacy_decision(self.request_for(self.member), MEMBER))
        stranger = make_user("legacy-stranger@example.com")
        self.assertFalse(legacy_decision(self.request_for(stranger), MEMBER))

    def test_admin_and_owner_use_the_legacy_rank(self):
        self.assertTrue(legacy_decision(self.request_for(self.admin), ADMIN))
        self.assertFalse(legacy_decision(self.request_for(self.member), ADMIN))
        self.assertTrue(legacy_decision(self.request_for(self.owner), OWNER))
        self.assertFalse(legacy_decision(self.request_for(self.admin), OWNER))

    def test_team_manager_manages_only_their_team(self):
        manager = self.request_for(self.team_manager)
        self.assertTrue(legacy_decision(manager, ADMIN_OR_TEAM_MANAGER, team=self.team))
        other = make_team(self.organization, name="Other team", creator=self.owner)
        self.assertFalse(legacy_decision(manager, ADMIN_OR_TEAM_MANAGER, team=other))
        self.assertFalse(
            legacy_decision(
                self.request_for(self.member), ADMIN_OR_TEAM_MANAGER, team=self.team
            )
        )

    def test_an_unknown_rule_denies(self):
        self.assertFalse(legacy_decision(self.request_for(self.owner), "everyone"))


class GateModeTests(TestCase):
    def setUp(self):
        self.owner = make_user("gate-owner@example.com")
        self.member = make_user("gate-member@example.com")
        self.organization = make_org("Gate modes", self.owner)
        add_member(self.organization, self.member)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Gate team", creator=self.owner)
        connect_team(self.project, self.team)
        self.task = make_task(self.organization, self.project, self.owner)

    def request_for(self, user):
        request = HttpRequest()
        request.user = user
        request.organization = self.organization
        request.membership = Membership.objects.filter(
            user=user, organization=self.organization
        ).first()
        return attach_session(request, request.membership)

    @override_settings(ACCESS_CONTROL_MODE="legacy")
    def test_legacy_mode_returns_the_legacy_answer_and_ignores_the_resolver(self):
        request = self.request_for(self.member)
        self.assertFalse(new_decision(request, "project.view", project=self.project))
        self.assertTrue(
            decision(request, "project.view", project=self.project, legacy=MEMBER)
        )

    @override_settings(ACCESS_CONTROL_MODE="shadow")
    def test_shadow_mode_preserves_the_legacy_answer(self):
        request = self.request_for(self.member)
        self.assertTrue(
            decision(request, "project.view", project=self.project, legacy=MEMBER)
        )
        # And the resolver still denies underneath, which is what Stage 12 logs.
        self.assertFalse(new_decision(request, "project.view", project=self.project))

    @override_settings(ACCESS_CONTROL_MODE="enforce")
    def test_enforce_mode_returns_the_resolver_answer(self):
        request = self.request_for(self.member)
        self.assertFalse(
            decision(request, "project.view", project=self.project, legacy=MEMBER)
        )
        add_project_member(self.project, self.member)
        self.assertTrue(
            decision(request, "project.view", project=self.project, legacy=MEMBER)
        )

    @override_settings(ACCESS_CONTROL_MODE="enforce")
    def test_enforce_mode_requires_a_current_session(self):
        request = self.request_for(self.member)
        add_project_member(self.project, self.member)
        request.session = {}
        self.assertFalse(decision(request, "project.view", project=self.project))

    @override_settings(ACCESS_CONTROL_MODE="enforce")
    def test_an_administrator_keeps_working_through_the_grants(self):
        request = self.request_for(self.owner)
        self.assertTrue(decision(request, "task.view", project=self.project))

    @override_settings(ACCESS_CONTROL_MODE="enforce")
    def test_an_external_member_is_denied_every_internal_code(self):
        from apps.organizations.models import MembershipType

        external = make_user("gate-client@example.com")
        membership = Membership.objects.create(
            organization=self.organization,
            user=external,
            membership_type=MembershipType.EXTERNAL,
            organization_role=None,
            legacy_role=None,
            is_active=True,
        )
        add_project_member(self.project, external, role="observer")
        request = HttpRequest()
        request.user = external
        request.organization = self.organization
        request.membership = membership
        attach_session(request, membership)
        self.assertTrue(decision(request, "task.view", project=self.project))
        self.assertFalse(decision(request, "task.assign", project=self.project))
        self.assertFalse(decision(request, "organization.view"))


class PermissionRequiredDecoratorTests(TestCase):
    def setUp(self):
        self.owner = make_user("deco-owner@example.com")
        self.member = make_user("deco-member@example.com")
        self.organization = make_org("Decorator", self.owner)
        add_member(self.organization, self.member)
        self.project = make_project(self.organization, self.owner, name="Decorated")

    def run_view(self, user, url, **view_kwargs):
        self.client.force_login(user)
        return self.client.get(url, **view_kwargs)

    @override_settings(ACCESS_CONTROL_MODE="enforce")
    def test_a_denied_organization_scope_is_a_403(self):
        @permission_required("organization.manage_members")
        def view(request):
            return HttpResponse("ok")

        request = RequestFactory().get("/")
        request.user = self.member
        request.membership = Membership.objects.get(
            user=self.member, organization=self.organization
        )
        attach_session(request, request.membership)
        with self.assertRaises(PermissionDenied):
            view(request)

    def test_a_project_scope_needs_the_object_kwarg(self):
        with self.assertRaises(ImproperlyConfigured):
            permission_required("project.view", scope="project")

    @override_settings(ACCESS_CONTROL_MODE="enforce")
    def test_a_foreign_project_is_a_404_not_a_403(self):
        other_owner = make_user("deco-foreign@example.com")
        other = make_org("Decorator foreign", other_owner)
        foreign = make_project(other, other_owner, name="Foreign")

        @permission_required("project.view", scope="project", object_kwarg="pk")
        def view(request, pk):
            return HttpResponse("ok")

        request = RequestFactory().get("/")
        request.user = self.owner
        request.organization = self.organization
        request.membership = Membership.objects.get(
            user=self.owner, organization=self.organization
        )
        attach_session(request, request.membership)
        from django.http import Http404

        with self.assertRaises(Http404):
            view(request, pk=foreign.pk)

    @override_settings(ACCESS_CONTROL_MODE="enforce")
    def test_the_decorator_allows_an_admitted_member(self):
        add_project_member(self.project, self.member)

        @permission_required("project.view", scope="project", object_kwarg="pk")
        def view(request, pk):
            return HttpResponse("ok")

        request = RequestFactory().get("/")
        request.user = self.member
        request.organization = self.organization
        request.membership = Membership.objects.get(
            user=self.member, organization=self.organization
        )
        attach_session(request, request.membership)
        self.assertEqual(view(request, pk=self.project.pk).status_code, 200)

    @override_settings(ACCESS_CONTROL_MODE="enforce")
    def test_an_anonymous_caller_is_redirected_to_sign_in(self):
        @permission_required("organization.view")
        def view(request):
            return HttpResponse("ok")

        from django.contrib.auth.models import AnonymousUser

        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        response = view(request)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response["Location"])


class FakeView:
    def __init__(self, project=None, team=None):
        self._project = project
        self._team = team

    def get_permission_project(self):
        return self._project

    def get_permission_team(self):
        return self._team


class HasPermissionTests(TestCase):
    def setUp(self):
        self.owner = make_user("drf-owner@example.com")
        self.member = make_user("drf-member@example.com")
        self.organization = make_org("DRF permission", self.owner)
        add_member(self.organization, self.member)
        self.project = make_project(self.organization, self.owner)

    def request_for(self, user):
        django_request = HttpRequest()
        django_request.user = user
        django_request.organization = self.organization
        django_request.membership = Membership.objects.filter(
            user=user, organization=self.organization
        ).first()
        attach_session(django_request, django_request.membership)
        return django_request

    @override_settings(ACCESS_CONTROL_MODE="enforce")
    def test_a_scoped_code_without_a_scope_object_denies(self):
        permission = HasPermission("project.view", scope="project")
        self.assertFalse(
            permission.has_permission(self.request_for(self.owner), FakeView())
        )
        self.assertFalse(
            HasPermission("team.view", scope="team").has_permission(
                self.request_for(self.owner), FakeView()
            )
        )

    @override_settings(ACCESS_CONTROL_MODE="enforce")
    def test_it_agrees_with_the_gate(self):
        request = self.request_for(self.member)
        permission = HasPermission("project.view", scope="project")
        self.assertFalse(permission.has_permission(request, FakeView(self.project)))
        add_project_member(self.project, self.member)
        request = self.request_for(self.member)
        self.assertTrue(permission.has_permission(request, FakeView(self.project)))

    def test_legacy_mode_uses_the_named_rule(self):
        permission = HasPermission("project.view", legacy=MEMBER)
        self.assertTrue(
            permission.has_permission(self.request_for(self.member), FakeView())
        )


class PermissionMapTests(TestCase):
    def setUp(self):
        self.owner = make_user("map-owner@example.com")
        self.member = make_user("map-member@example.com")
        self.organization = make_org("Permission map", self.owner)
        add_member(self.organization, self.member)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Map team", creator=self.owner)
        connect_team(self.project, self.team)

    def request_for(self, user):
        request = HttpRequest()
        request.user = user
        request.organization = self.organization
        request.membership = Membership.objects.filter(
            user=user, organization=self.organization
        ).first()
        return attach_session(request, request.membership)

    def test_every_template_key_is_a_catalog_code(self):
        from apps.access.catalog import PERMISSION_CODES

        for name, code in TEMPLATE_CODES.items():
            self.assertIn(code, PERMISSION_CODES, name)

    def test_legacy_mode_matches_the_pre_phase_6_controls(self):
        member_map = permission_map(
            permissions_for(self.request_for(self.member)),
            project=self.project,
            request=self.request_for(self.member),
        )
        self.assertFalse(member_map["project_update"])
        self.assertTrue(member_map["task_create"])
        owner_map = permission_map(
            permissions_for(self.request_for(self.owner)),
            project=self.project,
            request=self.request_for(self.owner),
        )
        self.assertTrue(owner_map["project_update"])
        self.assertTrue(owner_map["team_manage_members"])

    @override_settings(ACCESS_CONTROL_MODE="enforce")
    def test_enforce_mode_reports_the_resolver(self):
        request = self.request_for(self.member)
        answers = permission_map(
            permissions_for(request), project=self.project, request=request
        )
        self.assertFalse(answers["project_view"])
        self.assertFalse(answers["task_create"])
        add_project_member(self.project, self.member)
        request = self.request_for(self.member)
        answers = permission_map(
            permissions_for(request), project=self.project, request=request
        )
        self.assertTrue(answers["project_view"])
        self.assertTrue(answers["task_create"])

    def test_a_context_without_a_request_answers_from_the_resolver(self):
        answers = permission_map(permissions_for(self.request_for(self.owner)))
        self.assertIsInstance(answers, dict)
        self.assertEqual(set(answers), set(TEMPLATE_CODES))

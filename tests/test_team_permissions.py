"""Team management authorization.

The team detail page offers management controls to organization administrators
and to managers of that specific team, so the endpoints behind those controls
must accept exactly the same people. These tests pin both halves: the endpoint
authorization and the visibility the template is given.
"""

from __future__ import annotations

from django.test import TestCase
from django.urls import reverse

from apps.organizations.middleware import SESSION_KEY
from apps.organizations.roles import Role
from apps.teams.models import Team, TeamMembership, TeamRole

from .factories import add_member, make_org, make_user


class TeamManagementTestCase(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)

        self.admin = make_user("admin@example.com")
        add_member(self.organization, self.admin, role=Role.ADMIN)

        self.manager = make_user("manager@example.com")
        add_member(self.organization, self.manager)

        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)

        self.candidate = make_user("candidate@example.com")
        add_member(self.organization, self.candidate)

        self.team = Team.objects.create(
            organization=self.organization, name="Platform", created_by=self.owner
        )
        self.other_team = Team.objects.create(
            organization=self.organization, name="Support", created_by=self.owner
        )
        TeamMembership.objects.create(
            team=self.team, user=self.manager, role=TeamRole.MANAGER
        )

    def login(self, user, organization=None):
        self.client.force_login(user)
        session = self.client.session
        session[SESSION_KEY] = str((organization or self.organization).pk)
        session.save()

    def add_url(self, team=None):
        return reverse("teams:add_member", kwargs={"pk": (team or self.team).pk})

    def membership_of(self, team, user):
        return TeamMembership.objects.get(team=team, user=user)


class TeamManagerEndpointTests(TeamManagementTestCase):
    def test_team_manager_can_add_a_member_to_their_own_team(self):
        self.login(self.manager)

        response = self.client.post(
            self.add_url(), {"user": str(self.candidate.pk), "role": TeamRole.MEMBER}
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            TeamMembership.objects.filter(
                team=self.team, user=self.candidate, role=TeamRole.MEMBER
            ).exists()
        )

    def test_team_manager_can_change_a_role_in_their_own_team(self):
        created = TeamMembership.objects.create(
            team=self.team, user=self.candidate, role=TeamRole.MEMBER
        )
        self.login(self.manager)

        response = self.client.post(
            reverse(
                "teams:update_member",
                kwargs={"pk": self.team.pk, "membership_id": created.pk},
            ),
            {"role": TeamRole.MANAGER},
        )

        self.assertEqual(response.status_code, 302)
        created.refresh_from_db()
        self.assertEqual(created.role, TeamRole.MANAGER)

    def test_team_manager_can_remove_a_member_from_their_own_team(self):
        created = TeamMembership.objects.create(
            team=self.team, user=self.candidate, role=TeamRole.MEMBER
        )
        self.login(self.manager)

        response = self.client.post(
            reverse(
                "teams:remove_member",
                kwargs={"pk": self.team.pk, "membership_id": created.pk},
            )
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(TeamMembership.objects.filter(pk=created.pk).exists())

    def test_team_manager_cannot_manage_a_different_team(self):
        self.login(self.manager)

        response = self.client.post(
            self.add_url(self.other_team),
            {"user": str(self.candidate.pk), "role": TeamRole.MEMBER},
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(TeamMembership.objects.filter(team=self.other_team).exists())

    def test_regular_member_cannot_manage_a_team(self):
        self.login(self.member)

        response = self.client.post(
            self.add_url(), {"user": str(self.candidate.pk), "role": TeamRole.MEMBER}
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            TeamMembership.objects.filter(team=self.team, user=self.candidate).exists()
        )

    def test_organization_admin_can_still_manage_any_team(self):
        self.login(self.admin)

        response = self.client.post(
            self.add_url(self.other_team),
            {"user": str(self.candidate.pk), "role": TeamRole.MEMBER},
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            TeamMembership.objects.filter(
                team=self.other_team, user=self.candidate
            ).exists()
        )

    def test_team_creation_remains_an_organization_admin_operation(self):
        self.login(self.manager)

        response = self.client.post(
            reverse("teams:create"), {"name": "Shadow", "description": ""}
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Team.objects.filter(name="Shadow").exists())


class TeamManagementIsolationTests(TeamManagementTestCase):
    def test_foreign_team_is_not_reachable(self):
        outsider = make_user("outsider@example.com")
        other_org = make_org("Other", outsider)
        self.login(outsider, other_org)

        response = self.client.post(
            self.add_url(),
            {"user": str(outsider.pk), "role": TeamRole.MEMBER},
        )

        self.assertEqual(response.status_code, 404)

    def test_manager_of_one_organization_cannot_manage_another(self):
        outsider = make_user("outsider@example.com")
        other_org = make_org("Other", outsider)
        outsider_team = Team.objects.create(
            organization=other_org, name="Elsewhere", created_by=outsider
        )
        # Same user is a team manager in their own organization only.
        TeamMembership.objects.create(
            team=outsider_team, user=outsider, role=TeamRole.MANAGER
        )
        self.login(outsider, other_org)

        response = self.client.post(
            self.add_url(),
            {"user": str(outsider.pk), "role": TeamRole.MEMBER},
        )

        self.assertEqual(response.status_code, 404)


class TeamManagementVisibilityTests(TeamManagementTestCase):
    def test_manager_sees_controls_for_their_team(self):
        self.login(self.manager)
        response = self.client.get(reverse("teams:detail", kwargs={"pk": self.team.pk}))

        self.assertTrue(response.context["can_manage"])
        self.assertContains(response, self.add_url())

    def test_regular_member_sees_no_controls(self):
        self.login(self.member)
        response = self.client.get(reverse("teams:detail", kwargs={"pk": self.team.pk}))

        self.assertFalse(response.context["can_manage"])
        self.assertNotContains(response, self.add_url())

    def test_administrator_sees_controls_on_every_team(self):
        self.login(self.admin)
        response = self.client.get(
            reverse("teams:detail", kwargs={"pk": self.other_team.pk})
        )

        self.assertTrue(response.context["can_manage"])
        self.assertContains(response, self.add_url(self.other_team))

    def test_manager_sees_no_controls_on_another_team(self):
        self.login(self.manager)
        response = self.client.get(
            reverse("teams:detail", kwargs={"pk": self.other_team.pk})
        )

        self.assertFalse(response.context["can_manage"])
        self.assertNotContains(response, self.add_url(self.other_team))

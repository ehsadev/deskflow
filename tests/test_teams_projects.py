from __future__ import annotations

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.access.services import role_instance_for_key
from apps.organizations.middleware import SESSION_KEY
from apps.organizations.roles import Role
from apps.projects.models import Project
from apps.teams.models import Team, TeamMembership

from .factories import add_member, make_org, make_project, make_user


class TeamMembershipTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.team = Team.objects.create(
            organization=self.organization, name="Platform", created_by=self.owner
        )

    def test_organization_member_can_join_team(self):
        member = make_user("member@example.com")
        add_member(self.organization, member)

        membership = TeamMembership(
            team=self.team,
            user=member,
            role=role_instance_for_key(
                organization=self.organization, key="team_member"
            ),
        )
        membership.full_clean()
        membership.save()
        self.assertTrue(
            TeamMembership.objects.filter(team=self.team, user=member).exists()
        )

    def test_outsider_cannot_join_team(self):
        outsider = make_user("outsider@example.com")
        membership = TeamMembership(
            team=self.team,
            user=outsider,
            role=role_instance_for_key(
                organization=self.organization, key="team_member"
            ),
        )
        with self.assertRaises(ValidationError):
            membership.full_clean()

    def test_team_names_are_unique_per_organization(self):
        from django.db import IntegrityError

        with self.assertRaises(IntegrityError):
            Team.objects.create(organization=self.organization, name="Platform")


class TeamViewsTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)

    def _login(self, user):
        self.client.force_login(user)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def test_admin_can_create_team(self):
        self._login(self.owner)
        response = self.client.post(
            reverse("teams:create"), {"name": "Support", "description": ""}
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Team.objects.filter(name="Support").exists())

    def test_member_cannot_create_team(self):
        self._login(self.member)
        response = self.client.post(
            reverse("teams:create"), {"name": "Shadow", "description": ""}
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Team.objects.filter(name="Shadow").exists())


class ProjectCreationFlowTests(TestCase):
    """The organization -> team -> project flow reported as broken."""

    def setUp(self):
        self.owner = make_user("flow-owner@example.com")
        self.organization = make_org("Flow", self.owner)
        self.team = Team.objects.create(
            organization=self.organization, name="apidna", created_by=self.owner
        )

    def _login(self, user, organization):
        self.client.force_login(user)
        session = self.client.session
        session[SESSION_KEY] = str(organization.pk)
        session.save()

    def _payload(self, team, name="Apollo"):
        return {
            "name": name,
            "description": "",
            "status": "planned",
            "team": str(team.pk) if team is not None else "",
            "start_date": "",
            "due_date": "",
        }

    def test_admin_creates_project_with_a_team_from_the_active_organization(self):
        self._login(self.owner, self.organization)

        response = self.client.post(
            reverse("projects:create"), self._payload(self.team)
        )

        self.assertEqual(response.status_code, 302)
        project = Project.objects.get(name="Apollo")
        self.assertEqual(project.organization, self.organization)
        self.assertEqual(project.team, self.team)

    def test_project_team_may_be_left_empty(self):
        self._login(self.owner, self.organization)

        response = self.client.post(reverse("projects:create"), self._payload(None))

        self.assertEqual(response.status_code, 302)
        project = Project.objects.get(name="Apollo")
        self.assertIsNone(project.team)
        self.assertEqual(project.organization, self.organization)

    def test_form_offers_only_teams_from_the_active_organization(self):
        other_owner = make_user("flow-other@example.com")
        other_org = make_org("Other Flow", other_owner)
        Team.objects.create(
            organization=other_org, name="elsewhere", created_by=other_owner
        )
        self._login(self.owner, self.organization)

        response = self.client.get(reverse("projects:create"))

        self.assertEqual(response.status_code, 200)
        teams = response.context["form"].fields["team"].queryset
        self.assertIn(self.team, teams)
        self.assertFalse(teams.filter(organization=other_org).exists())

    def test_foreign_team_in_a_manipulated_post_is_rejected(self):
        other_owner = make_user("flow-other@example.com")
        other_org = make_org("Other Flow", other_owner)
        foreign_team = Team.objects.create(
            organization=other_org, name="elsewhere", created_by=other_owner
        )
        self._login(self.owner, self.organization)

        response = self.client.post(
            reverse("projects:create"), self._payload(foreign_team)
        )

        self.assertEqual(response.status_code, 200)
        team_errors = response.context["form"].errors["team"]
        self.assertIn("valid choice", team_errors[0].lower())
        self.assertFalse(Project.objects.filter(name="Apollo").exists())

    def test_multi_organization_user_gets_the_active_organization(self):
        second_owner = make_user("flow-second@example.com")
        second_org = make_org("Second Flow", second_owner)
        add_member(second_org, self.owner, role=Role.ADMIN)
        second_team = Team.objects.create(
            organization=second_org, name="second-team", created_by=second_owner
        )
        self._login(self.owner, second_org)

        response = self.client.get(reverse("projects:create"))

        self.assertEqual(response.status_code, 200)
        teams = response.context["form"].fields["team"].queryset
        self.assertIn(second_team, teams)
        self.assertNotIn(self.team, teams)

        response = self.client.post(
            reverse("projects:create"), self._payload(second_team)
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Project.objects.get(name="Apollo").organization, second_org)

    def test_user_without_an_organization_cannot_reach_project_creation(self):
        loner = make_user("flow-loner@example.com")
        self.client.force_login(loner)

        response = self.client.get(reverse("projects:create"))

        self.assertRedirects(response, reverse("organizations:list"))

    def test_project_update_keeps_the_same_team(self):
        project = make_project(self.organization, self.owner)
        self._login(self.owner, self.organization)

        response = self.client.post(
            reverse("projects:update", args=[project.pk]),
            self._payload(self.team, name="Renamed"),
        )

        self.assertEqual(response.status_code, 302)
        project.refresh_from_db()
        self.assertEqual(project.name, "Renamed")
        self.assertEqual(project.team, self.team)
        self.assertEqual(project.organization, self.organization)


class ProjectTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.other_owner = make_user("other@example.com")
        self.other_org = make_org("Other", self.other_owner)

    def test_project_team_must_belong_to_same_organization(self):
        foreign_team = Team.objects.create(
            organization=self.other_org, name="Foreign", created_by=self.other_owner
        )
        project = Project(organization=self.organization, name="Bad", team=foreign_team)
        with self.assertRaises(ValidationError):
            project.full_clean()

    def test_due_date_cannot_precede_start_date(self):
        from datetime import date

        project = Project(
            organization=self.organization,
            name="Backwards",
            start_date=date(2026, 5, 1),
            due_date=date(2026, 4, 1),
        )
        with self.assertRaises(ValidationError):
            project.full_clean()

    def test_member_cannot_create_project(self):
        member = make_user("member@example.com")
        add_member(self.organization, member)
        self.client.force_login(member)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

        response = self.client.post(
            reverse("projects:create"),
            {
                "name": "Nope",
                "description": "",
                "status": "planned",
                "team": "",
                "start_date": "",
                "due_date": "",
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Project.objects.filter(name="Nope").exists())

    def test_project_list_annotations(self):
        project = make_project(self.organization, self.owner)
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

        from .factories import make_task

        make_task(self.organization, project, self.owner)

        response = self.client.get(reverse("projects:list"))
        self.assertEqual(response.status_code, 200)
        listed = response.context["projects"].get(pk=project.pk)
        self.assertEqual(listed.task_count, 1)
        self.assertEqual(listed.open_task_count, 1)

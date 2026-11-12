from __future__ import annotations

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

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

        membership = TeamMembership(team=self.team, user=member)
        membership.full_clean()
        membership.save()
        self.assertTrue(TeamMembership.objects.filter(team=self.team, user=member).exists())

    def test_outsider_cannot_join_team(self):
        outsider = make_user("outsider@example.com")
        membership = TeamMembership(team=self.team, user=outsider)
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
        session[SESSION_KEY] = self.organization.pk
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
        project = Project(
            organization=self.organization, name="Bad", team=foreign_team
        )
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
        session[SESSION_KEY] = self.organization.pk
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
        session[SESSION_KEY] = self.organization.pk
        session.save()

        from .factories import make_task

        make_task(self.organization, project, self.owner)

        response = self.client.get(reverse("projects:list"))
        self.assertEqual(response.status_code, 200)
        listed = response.context["projects"].get(pk=project.pk)
        self.assertEqual(listed.task_count, 1)
        self.assertEqual(listed.open_task_count, 1)

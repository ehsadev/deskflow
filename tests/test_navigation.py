"""Phase 6 — internal navigation is permission aware (migration plan §8.4).

Hidden navigation is presentation. Every route still asks the gate itself, which
the direct-URL assertions here check.
"""

from __future__ import annotations

from django.test import TestCase, override_settings
from django.urls import reverse

from .factories import (
    add_member,
    add_project_member,
    connect_team,
    make_org,
    make_project,
    make_task,
    make_team,
    make_user,
)


@override_settings(ACCESS_CONTROL_MODE="enforce")
class NavigationTests(TestCase):
    def setUp(self):
        self.owner = make_user("nav-owner@example.com")
        self.member = make_user("nav-member@example.com")
        self.contributor = make_user("nav-contributor@example.com")
        self.organization = make_org("Navigation", self.owner)
        add_member(self.organization, self.member)
        add_member(self.organization, self.contributor)
        self.project = make_project(self.organization, self.owner, name="Nav project")
        self.team = make_team(self.organization, name="Nav team", creator=self.owner)
        connect_team(self.project, self.team)
        self.task = make_task(self.organization, self.project, self.owner)
        add_project_member(self.project, self.contributor, role="project_contributor")

    def test_an_unadmitted_member_loses_the_project_task_and_team_links(self):
        self.client.force_login(self.member)
        response = self.client.get(reverse("dashboard:index"))
        navigation = response.context["navigation"]
        self.assertFalse(navigation["tasks"])
        self.assertFalse(navigation["projects"])
        self.assertFalse(navigation["teams"])
        self.assertTrue(navigation["tickets"])
        self.assertTrue(navigation["organization"])
        self.assertNotContains(response, f'href="{reverse("tasks:list")}"')

    def test_an_admitted_member_sees_the_work_links(self):
        self.client.force_login(self.contributor)
        response = self.client.get(reverse("dashboard:index"))
        navigation = response.context["navigation"]
        self.assertTrue(navigation["tasks"])
        self.assertTrue(navigation["projects"])
        self.assertFalse(navigation["teams"])
        self.assertContains(response, f'href="{reverse("tasks:list")}"')

    def test_the_administrator_sees_every_link(self):
        self.client.force_login(self.owner)
        navigation = self.client.get(reverse("dashboard:index")).context["navigation"]
        for key in (
            "dashboard",
            "tasks",
            "tickets",
            "projects",
            "teams",
            "organization",
        ):
            self.assertTrue(navigation[key], key)

    def test_hidden_navigation_is_not_the_boundary(self):
        self.client.force_login(self.member)
        # The list route answers (empty) rather than relying on the hidden link…
        self.assertEqual(self.client.get(reverse("tasks:list")).status_code, 200)
        # …and the object route denies on its own.
        self.assertEqual(
            self.client.get(reverse("tasks:detail", args=[self.task.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                reverse("projects:detail", args=[self.project.pk])
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("teams:detail", args=[self.team.pk])).status_code,
            404,
        )

    def test_legacy_mode_keeps_the_existing_layout(self):
        with self.settings(ACCESS_CONTROL_MODE="legacy"):
            self.client.force_login(self.member)
            navigation = self.client.get(reverse("dashboard:index")).context[
                "navigation"
            ]
            for key in (
                "dashboard",
                "tasks",
                "tickets",
                "projects",
                "teams",
                "organization",
            ):
                self.assertTrue(navigation[key], key)

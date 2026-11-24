"""Phase 6 — project HTML surfaces under enforcement (design §8.1, §10)."""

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
class ProjectHtmlAuthorizationTests(TestCase):
    def setUp(self):
        self.owner = make_user("project-owner@example.com")
        self.member = make_user("project-member@example.com")
        self.lead = make_user("project-lead@example.com")
        self.observer = make_user("project-observer@example.com")
        self.organization = make_org("Project auth", self.owner)
        add_member(self.organization, self.member)
        add_member(self.organization, self.lead)
        add_member(self.organization, self.observer)
        self.project = make_project(self.organization, self.owner, name="The project")
        self.team = make_team(
            self.organization, name="Project team", creator=self.owner
        )
        connect_team(self.project, self.team)
        self.task = make_task(self.organization, self.project, self.owner)
        add_project_member(self.project, self.lead, role="project_lead")
        add_project_member(self.project, self.observer, role="observer")

    def test_an_unadmitted_member_sees_no_project(self):
        self.client.force_login(self.member)
        listing = self.client.get(reverse("projects:list"))
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(list(listing.context["projects"]), [])
        self.assertEqual(
            self.client.get(
                reverse("projects:detail", args=[self.project.pk])
            ).status_code,
            404,
        )

    def test_an_unadmitted_member_cannot_create_edit_or_manage(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("projects:create")).status_code, 403)
        for name in (
            "projects:update",
            "projects:add_member",
            "projects:disconnect_team",
        ):
            with self.subTest(name=name):
                args = (
                    [self.project.pk, self.team.pk]
                    if name == "projects:disconnect_team"
                    else [self.project.pk]
                )
                self.assertEqual(
                    self.client.post(reverse(name, args=args)).status_code, 404
                )

    def test_an_admitted_observer_reads_but_does_not_manage(self):
        self.client.force_login(self.observer)
        detail = self.client.get(reverse("projects:detail", args=[self.project.pk]))
        self.assertEqual(detail.status_code, 200)
        # project.view_members is not in the observer preset (design §7.2).
        self.assertEqual(list(detail.context["memberships"]), [])
        self.assertIsNone(detail.context["member_form"])
        self.assertNotContains(detail, "Add a member")
        self.assertEqual(
            self.client.get(
                reverse("projects:update", args=[self.project.pk])
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("projects:add_member", args=[self.project.pk])
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse(
                    "projects:disconnect_team", args=[self.project.pk, self.team.pk]
                )
            ).status_code,
            403,
        )

    def test_a_project_lead_manages_the_project(self):
        self.client.force_login(self.lead)
        detail = self.client.get(reverse("projects:detail", args=[self.project.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(list(detail.context["memberships"]))
        self.assertEqual(
            self.client.get(
                reverse("projects:update", args=[self.project.pk])
            ).status_code,
            200,
        )

    def test_the_organization_grant_admits_without_a_project_row(self):
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.get(
                reverse("projects:detail", args=[self.project.pk])
            ).status_code,
            200,
        )

    def test_a_foreign_project_is_404(self):
        other_owner = make_user("project-foreign@example.com")
        other = make_org("Project foreign", other_owner)
        foreign = make_project(other, other_owner, name="Foreign")
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.get(reverse("projects:detail", args=[foreign.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("projects:update", args=[foreign.pk])).status_code,
            404,
        )

    def test_the_list_excludes_a_project_the_user_is_not_admitted_to(self):
        other = make_project(self.organization, self.owner, name="Other project")
        self.client.force_login(self.lead)
        response = self.client.get(reverse("projects:list"))
        names = [project.name for project in response.context["projects"]]
        self.assertEqual(names, ["The project"])
        self.assertNotIn(other.name, names)

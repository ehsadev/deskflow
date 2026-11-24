"""Phase 6 — API authorization and HTML/API parity (design §8.1, §11.3).

A person may not gain access through the API that the equivalent HTML operation
refuses. Each parity assertion drives both paths for the same user and object.
"""

from __future__ import annotations

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.access.models import Role, RolePermission
from apps.organizations.models import Membership
from apps.projects.models import ProjectMembership
from apps.tasks.models import TaskStatus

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


def api(name, organization, *pk):
    kwargs = {"org_slug": organization.slug}
    if pk:
        kwargs["pk"] = pk[0]
    return reverse(name, kwargs=kwargs)


@override_settings(ACCESS_CONTROL_MODE="enforce")
class ApiAuthorizationTests(TestCase):
    def setUp(self):
        self.owner = make_user("api-owner@example.com")
        self.member = make_user("api-member@example.com")
        self.contributor = make_user("api-contributor@example.com")
        self.observer = make_user("api-observer@example.com")
        self.organization = make_org("API auth", self.owner)
        add_member(self.organization, self.member)
        add_member(self.organization, self.contributor)
        add_member(self.organization, self.observer)
        self.project = make_project(self.organization, self.owner, name="API project")
        self.team = make_team(self.organization, name="API team", creator=self.owner)
        connect_team(self.project, self.team)
        add_team_member(self.team, self.member)
        add_team_member(self.team, self.contributor)
        self.task = make_task(self.organization, self.project, self.owner)
        add_project_member(self.project, self.contributor, role="project_contributor")
        add_project_member(self.project, self.observer, role="observer")

    # -- task endpoints -------------------------------------------------------

    def test_an_unadmitted_member_gets_no_task_and_no_detail(self):
        self.client.force_login(self.member)
        listing = self.client.get(api("api-v1:task-list", self.organization))
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.json()["results"], [])
        for name in ("task-detail", "task-comments"):
            with self.subTest(name=name):
                response = self.client.get(
                    api(f"api-v1:{name}", self.organization, self.task.pk)
                )
                self.assertEqual(response.status_code, 404)
        for name in ("task-transition", "task-assign"):
            with self.subTest(name=name):
                response = self.client.post(
                    api(f"api-v1:{name}", self.organization, self.task.pk),
                    {},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 404)
        self.assertEqual(
            self.client.patch(
                api("api-v1:task-detail", self.organization, self.task.pk),
                {"title": "Changed"},
                content_type="application/json",
            ).status_code,
            404,
        )

    def test_an_admitted_contributor_uses_the_task_endpoints(self):
        self.client.force_login(self.contributor)
        listing = self.client.get(api("api-v1:task-list", self.organization))
        self.assertEqual(len(listing.json()["results"]), 1)
        patch = self.client.patch(
            api("api-v1:task-detail", self.organization, self.task.pk),
            {"title": "Renamed"},
            content_type="application/json",
        )
        self.assertEqual(patch.status_code, 200)
        transition = self.client.post(
            api("api-v1:task-transition", self.organization, self.task.pk),
            {"status": TaskStatus.TODO},
            content_type="application/json",
        )
        self.assertEqual(transition.status_code, 200)
        comment = self.client.post(
            api("api-v1:task-comments", self.organization, self.task.pk),
            {"body": "Looks good"},
            content_type="application/json",
        )
        self.assertEqual(comment.status_code, 201)
        assign = self.client.post(
            api("api-v1:task-assign", self.organization, self.task.pk),
            {"assignee_id": str(self.contributor.pk)},
            content_type="application/json",
        )
        self.assertEqual(assign.status_code, 200)

    def test_an_observer_reads_but_does_not_write(self):
        self.client.force_login(self.observer)
        self.assertEqual(
            self.client.get(
                api("api-v1:task-detail", self.organization, self.task.pk)
            ).status_code,
            200,
        )
        for name, data in (
            ("task-transition", {"status": TaskStatus.TODO}),
            ("task-assign", {"assignee_id": None}),
            ("task-comments", {"body": "nope"}),
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    self.client.post(
                        api(f"api-v1:{name}", self.organization, self.task.pk),
                        data,
                        content_type="application/json",
                    ).status_code,
                    403,
                )
        self.assertEqual(
            self.client.patch(
                api("api-v1:task-detail", self.organization, self.task.pk),
                {"title": "nope"},
                content_type="application/json",
            ).status_code,
            403,
        )

    def test_assignment_to_an_unadmitted_person_is_a_404(self):
        # ``member`` is on the team, so only admission distinguishes them.
        self.client.force_login(self.contributor)
        response = self.client.post(
            api("api-v1:task-assign", self.organization, self.task.pk),
            {"assignee_id": str(self.member.pk)},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 404)
        self.task.refresh_from_db()
        self.assertIsNone(self.task.assignee)

    # -- project and team endpoints -------------------------------------------

    def test_project_endpoints_hide_unadmitted_projects(self):
        self.client.force_login(self.member)
        listing = self.client.get(api("api-v1:project-list", self.organization))
        self.assertEqual(listing.json()["results"], [])
        self.assertEqual(
            self.client.get(
                api("api-v1:project-detail", self.organization, self.project.pk)
            ).status_code,
            404,
        )
        created = self.client.post(
            api("api-v1:project-list", self.organization),
            {"name": "Sneaky"},
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 403)

    def test_team_endpoints_hide_unjoined_teams(self):
        stranger = make_user("api-stranger@example.com")
        add_member(self.organization, stranger)
        self.client.force_login(stranger)
        listing = self.client.get(api("api-v1:team-list", self.organization))
        self.assertEqual(listing.json()["results"], [])
        self.assertEqual(
            self.client.get(
                api("api-v1:team-detail", self.organization, self.team.pk)
            ).status_code,
            404,
        )

    def test_a_team_member_cannot_patch_the_team(self):
        self.client.force_login(self.member)
        self.assertEqual(
            self.client.patch(
                api("api-v1:team-detail", self.organization, self.team.pk),
                {"name": "Renamed"},
                content_type="application/json",
            ).status_code,
            403,
        )

    def test_the_member_roster_requires_view_members(self):
        role = Role.objects.create(
            organization=self.organization,
            key="no_directory",
            name="No directory",
            scope_type="organization",
            is_system=False,
        )
        for code in ("organization.view", "project.view"):
            RolePermission.objects.create(role=role, permission_id=code)
        Membership.objects.filter(
            organization=self.organization, user=self.member
        ).update(organization_role=role, legacy_role=None)
        self.client.force_login(self.member)
        self.assertEqual(
            self.client.get(
                api("api-v1:membership-list", self.organization)
            ).status_code,
            403,
        )
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.get(
                api("api-v1:membership-list", self.organization)
            ).status_code,
            200,
        )

    # -- parity ---------------------------------------------------------------

    def test_html_and_api_agree_on_task_detail_for_every_role(self):
        for user, html_status, api_status in (
            (self.member, 404, 404),
            (self.observer, 200, 200),
            (self.contributor, 200, 200),
            (self.owner, 200, 200),
        ):
            with self.subTest(user=user.email):
                self.client.force_login(user)
                self.assertEqual(
                    self.client.get(
                        reverse("tasks:detail", args=[self.task.pk])
                    ).status_code,
                    html_status,
                )
                self.assertEqual(
                    self.client.get(
                        api("api-v1:task-detail", self.organization, self.task.pk)
                    ).status_code,
                    api_status,
                )

    def test_html_and_api_agree_on_edit_for_every_role(self):
        for user, html_status, api_status in (
            (self.member, 404, 404),
            (self.observer, 403, 403),
            (self.contributor, 200, 200),
        ):
            with self.subTest(user=user.email):
                self.client.force_login(user)
                self.assertEqual(
                    self.client.get(
                        reverse("tasks:update", args=[self.task.pk])
                    ).status_code,
                    html_status,
                )
                self.assertEqual(
                    self.client.patch(
                        api("api-v1:task-detail", self.organization, self.task.pk),
                        {"title": "Parity"},
                        content_type="application/json",
                    ).status_code,
                    api_status,
                )

    def test_a_task_cannot_be_reached_through_a_foreign_url(self):
        other_owner = make_user("api-foreign@example.com")
        other = make_org("API foreign", other_owner)
        foreign_project = make_project(other, other_owner, name="Foreign")
        foreign = make_task(other, foreign_project, other_owner)
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.get(
                api("api-v1:task-detail", self.organization, foreign.pk)
            ).status_code,
            404,
        )
        self.assertFalse(
            ProjectMembership.objects.filter(
                project__organization=self.organization, user=self.member
            ).exists()
        )

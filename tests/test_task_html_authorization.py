"""Phase 6 — task HTML surfaces under enforcement (design §8.1, §8.3).

The default mode is ``legacy`` so the existing suite keeps its pre-Phase-6
behaviour; every test here turns enforcement on, which is the mode the review
and Shadow Mode observation are about. Each case asserts both the list query and
the detail path, because they are separate code.
"""

from __future__ import annotations

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.tasks.models import Task, TaskStatus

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


@override_settings(ACCESS_CONTROL_MODE="enforce")
class TaskHtmlAuthorizationTests(TestCase):
    def setUp(self):
        self.owner = make_user("task-owner@example.com")
        self.member = make_user("task-member@example.com")
        self.contributor = make_user("task-contributor@example.com")
        self.observer = make_user("task-observer@example.com")
        self.organization = make_org("Task auth", self.owner)
        add_member(self.organization, self.member)
        add_member(self.organization, self.contributor)
        add_member(self.organization, self.observer)
        self.project = make_project(self.organization, self.owner, name="Task project")
        self.team = make_team(self.organization, name="Task team", creator=self.owner)
        connect_team(self.project, self.team)
        self.task = make_task(self.organization, self.project, self.owner)
        add_project_member(self.project, self.contributor, role="project_contributor")
        add_project_member(self.project, self.observer, role="observer")

    # -- organization membership is not admission -----------------------------

    def test_an_organization_member_without_admission_sees_no_task(self):
        self.client.force_login(self.member)
        response = self.client.get(reverse("tasks:list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["tasks"]), [])
        self.assertNotContains(response, self.task.title)

    def test_search_cannot_discover_an_unadmitted_task(self):
        self.client.force_login(self.member)
        response = self.client.get(reverse("tasks:list"), {"q": "Fix"})
        self.assertEqual(list(response.context["tasks"]), [])

    def test_detail_edit_status_assign_and_comment_are_404(self):
        self.client.force_login(self.member)
        self.assertEqual(
            self.client.get(reverse("tasks:detail", args=[self.task.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("tasks:update", args=[self.task.pk])).status_code,
            404,
        )
        for name, data in (
            ("tasks:change_status", {"status": TaskStatus.TODO}),
            ("tasks:assign", {"assignee": ""}),
            ("tasks:comment", {"body": "hello"}),
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    self.client.post(
                        reverse(name, args=[self.task.pk]), data
                    ).status_code,
                    404,
                )

    def test_creating_a_task_in_an_unadmitted_project_is_denied(self):
        self.client.force_login(self.member)
        response = self.client.post(
            reverse("tasks:create"),
            {
                "title": "Sneaky",
                "description": "",
                "project": str(self.project.pk),
                "team": str(self.team.pk),
                "priority": "medium",
                "assignee": "",
                "due_date": "",
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Task.objects.filter(title="Sneaky").exists())

    # -- admitted roles -------------------------------------------------------

    def test_an_admitted_contributor_can_open_and_change_the_task(self):
        self.client.force_login(self.contributor)
        detail = self.client.get(reverse("tasks:detail", args=[self.task.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(
            self.client.get(reverse("tasks:update", args=[self.task.pk])).status_code,
            200,
        )
        response = self.client.post(
            reverse("tasks:change_status", args=[self.task.pk]),
            {"status": TaskStatus.TODO},
        )
        self.assertEqual(response.status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, TaskStatus.TODO)

    def test_an_observer_cannot_perform_writes(self):
        self.client.force_login(self.observer)
        self.assertEqual(
            self.client.get(reverse("tasks:detail", args=[self.task.pk])).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(reverse("tasks:update", args=[self.task.pk])).status_code,
            403,
        )
        for name, data in (
            ("tasks:change_status", {"status": TaskStatus.TODO}),
            ("tasks:assign", {"assignee": ""}),
            ("tasks:comment", {"body": "hello"}),
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    self.client.post(
                        reverse(name, args=[self.task.pk]), data
                    ).status_code,
                    403,
                )

    def test_a_foreign_task_is_404(self):
        other_owner = make_user("task-foreign@example.com")
        other = make_org("Task foreign", other_owner)
        foreign_project = make_project(other, other_owner, name="Foreign")
        foreign_task = make_task(other, foreign_project, other_owner)
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.get(
                reverse("tasks:detail", args=[foreign_task.pk])
            ).status_code,
            404,
        )

    def test_assignee_candidates_are_admitted_and_eligible(self):
        # The plain member is on the team but not admitted to the project, so
        # assigning work to them would hand them a task they cannot open.
        add_team_member(self.team, self.member)
        add_team_member(self.team, self.contributor)
        self.client.force_login(self.contributor)
        response = self.client.get(reverse("tasks:detail", args=[self.task.pk]))
        self.assertContains(response, str(self.contributor.pk))
        self.assertNotContains(response, str(self.member.pk))

    def test_assigning_to_an_unadmitted_person_is_refused(self):
        add_team_member(self.team, self.member)
        self.client.force_login(self.contributor)
        response = self.client.post(
            reverse("tasks:assign", args=[self.task.pk]),
            {"assignee": str(self.member.pk)},
        )
        self.assertEqual(response.status_code, 404)
        self.task.refresh_from_db()
        self.assertIsNone(self.task.assignee)

    def test_the_task_list_never_shows_another_projects_task(self):
        other_project = make_project(self.organization, self.owner, name="Other")
        other_team = make_team(self.organization, name="Other team", creator=self.owner)
        connect_team(other_project, other_team)
        other_task = make_task(
            self.organization, other_project, self.owner, title="Other work"
        )
        self.client.force_login(self.contributor)
        response = self.client.get(reverse("tasks:list"))
        titles = [task.title for task in response.context["tasks"]]
        self.assertIn(self.task.title, titles)
        self.assertNotIn(other_task.title, titles)

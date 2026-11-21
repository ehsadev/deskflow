from __future__ import annotations

from unittest import mock

from django.test import TestCase
from django.urls import reverse

from apps.activity.models import Activity
from apps.notifications.models import EventType, Notification
from apps.projects.models import Project, ProjectMembership, ProjectStatus
from apps.tasks.models import Task, TaskStatus

from .factories import (
    add_member,
    add_team_member,
    connect_team,
    make_org,
    make_project,
    make_task,
    make_team,
    make_ticket,
    make_user,
)


class ApiAuthTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)

    def test_anonymous_access_is_denied(self):
        response = self.client.get(
            reverse("api-v1:task-list", kwargs={"org_slug": self.organization.slug})
        )
        self.assertIn(response.status_code, (401, 403))

    def test_organization_list_only_contains_memberships(self):
        stranger = make_user("stranger@example.com")
        make_org("Foreign", stranger)

        self.client.force_login(self.owner)
        response = self.client.get(reverse("api-v1:organization-list"))

        self.assertEqual(response.status_code, 200)
        names = [row["name"] for row in response.json()["results"]]
        self.assertEqual(names, ["Acme"])

    def test_non_member_gets_forbidden(self):
        stranger = make_user("stranger@example.com")
        self.client.force_login(stranger)

        response = self.client.get(
            reverse("api-v1:task-list", kwargs={"org_slug": self.organization.slug})
        )
        self.assertEqual(response.status_code, 403)

    def test_unknown_organization_is_not_found(self):
        self.client.force_login(self.owner)
        response = self.client.get(
            reverse("api-v1:task-list", kwargs={"org_slug": "does-not-exist"})
        )
        self.assertEqual(response.status_code, 404)


class ApiTaskTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)
        self.client.force_login(self.owner)
        self.list_url = reverse(
            "api-v1:task-list", kwargs={"org_slug": self.organization.slug}
        )

    def test_create_task_records_activity(self):
        response = self.client.post(
            self.list_url,
            {
                "title": "API task",
                "description": "created over the api",
                "project": self.project.pk,
                "team_id": self.team.pk,
                "priority": "high",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        task = self.project.tasks.get(title="API task")
        self.assertTrue(Activity.objects.filter(task=task, verb="created").exists())

    def test_create_task_rejects_foreign_project(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign_project = make_project(other_org, other_owner, name="Foreign")

        response = self.client.post(
            self.list_url,
            {
                "title": "Nope",
                "project": foreign_project.pk,
                "team_id": self.team.pk,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("project", response.json())

    def test_transition_endpoint_enforces_state_machine(self):
        task = make_task(self.organization, self.project, self.owner)
        url = reverse(
            "api-v1:task-transition",
            kwargs={"org_slug": self.organization.slug, "pk": task.pk},
        )

        invalid = self.client.post(
            url, {"status": TaskStatus.DONE}, content_type="application/json"
        )
        self.assertEqual(invalid.status_code, 400)

        valid = self.client.post(
            url, {"status": TaskStatus.TODO}, content_type="application/json"
        )
        self.assertEqual(valid.status_code, 200)
        self.assertEqual(valid.json()["status"], TaskStatus.TODO)

    def test_foreign_task_detail_is_not_found(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        other_project = make_project(other_org, other_owner, name="Foreign")
        foreign_task = make_task(other_org, other_project, other_owner, title="Secret")

        response = self.client.get(
            reverse(
                "api-v1:task-detail",
                kwargs={"org_slug": self.organization.slug, "pk": foreign_task.pk},
            )
        )
        self.assertEqual(response.status_code, 404)

    def test_comments_endpoint(self):
        task = make_task(self.organization, self.project, self.owner)
        url = reverse(
            "api-v1:task-comments",
            kwargs={"org_slug": self.organization.slug, "pk": task.pk},
        )
        created = self.client.post(
            url, {"body": "via api"}, content_type="application/json"
        )
        self.assertEqual(created.status_code, 201)

        listed = self.client.get(url)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()), 1)


class ApiTicketTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.client.force_login(self.owner)
        self.list_url = reverse(
            "api-v1:ticket-list", kwargs={"org_slug": self.organization.slug}
        )

    def test_ticket_numbers_come_from_the_service(self):
        first = self.client.post(
            self.list_url, {"subject": "One"}, content_type="application/json"
        )
        second = self.client.post(
            self.list_url, {"subject": "Two"}, content_type="application/json"
        )

        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(first.json()["number"], 1)
        self.assertEqual(second.json()["number"], 2)

    def test_requester_is_the_caller_and_status_is_read_only(self):
        response = self.client.post(
            self.list_url,
            {"subject": "Locked status", "status": "closed"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "open")
        self.assertEqual(response.json()["requester"]["email"], self.owner.email)


class ApiNotificationTests(TestCase):
    def setUp(self):
        self.actor = make_user("actor@example.com")
        self.recipient = make_user("recipient@example.com")
        self.organization = make_org("Acme", self.actor)
        make_ticket(self.organization, self.actor, subject="Something", assignee=None)

    def test_notifications_are_recipient_scoped(self):
        from apps.notifications.models import EventType
        from apps.notifications.services import notify

        notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TICKET_CREATED,
            title="Only for me",
            actor=self.actor,
        )

        self.client.force_login(self.recipient)
        own = self.client.get(reverse("api-v1:notification-list"))
        self.assertEqual(own.status_code, 200)
        self.assertEqual(len(own.json()["results"]), 1)

        self.client.force_login(self.actor)
        theirs = self.client.get(reverse("api-v1:notification-list"))
        self.assertEqual(theirs.status_code, 200)
        self.assertEqual(len(theirs.json()["results"]), 0)


class ApiTeamPermissionTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)

    def test_member_cannot_create_team_but_can_read(self):
        url = reverse("api-v1:team-list", kwargs={"org_slug": self.organization.slug})

        self.client.force_login(self.member)
        read = self.client.get(url)
        self.assertEqual(read.status_code, 200)

        write = self.client.post(
            url, {"name": "Shadow"}, content_type="application/json"
        )
        self.assertEqual(write.status_code, 403)


class ApiProjectCreationTests(TestCase):
    def test_creator_becomes_project_lead(self):
        owner = make_user("owner@example.com")
        organization = make_org("Acme", owner)
        self.client.force_login(owner)

        response = self.client.post(
            reverse("api-v1:project-list", kwargs={"org_slug": organization.slug}),
            {"name": "API project"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201, response.content)
        project = Project.objects.get(organization=organization, name="API project")
        memberships = ProjectMembership.objects.filter(project=project, user=owner)
        self.assertEqual(memberships.count(), 1)
        self.assertEqual(memberships.get().role.key, "project_lead")

    def test_membership_failure_rolls_back_the_project(self):
        owner = make_user("owner@example.com")
        organization = make_org("Acme", owner)
        self.client.force_login(owner)
        self.client.raise_request_exception = False

        with mock.patch(
            "apps.api.views.add_project_member",
            side_effect=RuntimeError("membership write failed"),
        ):
            response = self.client.post(
                reverse("api-v1:project-list", kwargs={"org_slug": organization.slug}),
                {"name": "Rolled back"},
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 500)
        self.assertFalse(
            Project.objects.filter(
                organization=organization, name="Rolled back"
            ).exists()
        )


class ApiTaskEditTests(TestCase):
    """PATCH must share the HTML edit rules and side effects."""

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.task = make_task(
            self.organization, self.project, self.owner, title="Original"
        )
        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)
        add_team_member(self.task.team, self.member)
        self.client.force_login(self.owner)

    def detail_url(self):
        return reverse(
            "api-v1:task-detail",
            kwargs={"org_slug": self.organization.slug, "pk": self.task.pk},
        )

    def test_patch_assignment_records_activity_and_notification_once(self):
        response = self.client.patch(
            self.detail_url(),
            {"assignee_id": str(self.member.pk)},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.task.refresh_from_db()
        self.assertEqual(self.task.assignee, self.member)
        self.assertEqual(
            Activity.objects.filter(task=self.task, verb="assigned").count(), 1
        )
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.member, event_type=EventType.TASK_ASSIGNED
            ).count(),
            1,
        )

    def test_patching_the_same_assignee_again_is_a_no_op(self):
        self.client.patch(
            self.detail_url(),
            {"assignee_id": str(self.member.pk)},
            content_type="application/json",
        )
        self.client.patch(
            self.detail_url(),
            {"assignee_id": str(self.member.pk), "title": "Renamed"},
            content_type="application/json",
        )

        self.assertEqual(
            Activity.objects.filter(task=self.task, verb="assigned").count(), 1
        )
        self.assertEqual(
            Notification.objects.filter(event_type=EventType.TASK_ASSIGNED).count(), 1
        )

    def test_patch_material_change_records_updated_activity(self):
        response = self.client.patch(
            self.detail_url(),
            {"title": "Renamed", "priority": "high"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Renamed")
        updated = Activity.objects.filter(task=self.task, verb="updated")
        self.assertEqual(updated.count(), 1)
        self.assertEqual(set(updated.get().metadata["fields"]), {"title", "priority"})
        self.assertFalse(
            Activity.objects.filter(task=self.task, verb="assigned").exists()
        )

    def test_patch_with_a_foreign_assignee_is_rejected(self):
        outsider = make_user("outsider@example.com")

        response = self.client.patch(
            self.detail_url(),
            {"assignee_id": str(outsider.pk)},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.task.refresh_from_db()
        self.assertIsNone(self.task.assignee)

    def test_existing_task_in_a_closed_project_can_be_edited(self):
        self.project.status = ProjectStatus.COMPLETED
        self.project.save(update_fields=["status", "updated_at"])

        response = self.client.patch(
            self.detail_url(),
            {"description": "Still editable"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.task.refresh_from_db()
        self.assertEqual(self.task.description, "Still editable")

    def test_creating_a_task_in_a_closed_project_is_rejected(self):
        self.project.status = ProjectStatus.ARCHIVED
        self.project.save(update_fields=["status", "updated_at"])

        response = self.client.post(
            reverse("api-v1:task-list", kwargs={"org_slug": self.organization.slug}),
            {"title": "Blocked", "project": str(self.project.pk)},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Task.objects.filter(title="Blocked").exists())

    def test_moving_a_task_into_a_closed_project_is_rejected(self):
        closed = make_project(self.organization, self.owner, name="Closed")
        closed.status = ProjectStatus.COMPLETED
        closed.save(update_fields=["status", "updated_at"])

        response = self.client.patch(
            self.detail_url(),
            {"project": str(closed.pk)},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.task.refresh_from_db()
        self.assertEqual(self.task.project, self.project)


class ApiTaskAssignmentTests(TestCase):
    """The API must accept exactly the assignees the HTML workflow accepts."""

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.task = make_task(
            self.organization, self.project, self.owner, title="Assign me"
        )

        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)
        add_team_member(self.task.team, self.member)
        add_team_member(self.task.team, self.owner)

        self.inactive = make_user("inactive@example.com")
        inactive_membership = add_member(self.organization, self.inactive)
        inactive_membership.is_active = False
        inactive_membership.save(update_fields=["is_active"])
        add_team_member(self.task.team, self.inactive)

        self.outsider = make_user("outsider@example.com")
        self.other_organization = make_org("Other", self.outsider)

    def assign_url(self):
        return reverse(
            "api-v1:task-assign",
            kwargs={"org_slug": self.organization.slug, "pk": self.task.pk},
        )

    def assign(self, assignee_id):
        return self.client.post(
            self.assign_url(),
            {"assignee_id": assignee_id},
            content_type="application/json",
        )

    def test_active_member_can_be_assigned(self):
        self.client.force_login(self.owner)

        response = self.assign(str(self.member.pk))

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["assignee"]["id"], str(self.member.pk))
        self.task.refresh_from_db()
        self.assertEqual(self.task.assignee, self.member)

    def test_inactive_member_is_rejected(self):
        self.client.force_login(self.owner)

        response = self.assign(str(self.inactive.pk))

        self.assertEqual(response.status_code, 404)
        self.assertNotIn("inactive@example.com", response.content.decode())
        self.task.refresh_from_db()
        self.assertIsNone(self.task.assignee)

    def test_member_of_another_organization_is_rejected(self):
        self.client.force_login(self.owner)

        response = self.assign(str(self.outsider.pk))

        self.assertEqual(response.status_code, 404)
        self.assertNotIn("outsider@example.com", response.content.decode())
        self.task.refresh_from_db()
        self.assertIsNone(self.task.assignee)

    def test_unknown_user_is_rejected(self):
        self.client.force_login(self.owner)

        response = self.assign("00000000-0000-0000-0000-000000000000")

        self.assertEqual(response.status_code, 404)

    def test_anonymous_caller_is_denied(self):
        response = self.assign(str(self.member.pk))

        self.assertIn(response.status_code, (401, 403))
        self.task.refresh_from_db()
        self.assertIsNone(self.task.assignee)

    def test_non_member_caller_is_forbidden(self):
        self.client.force_login(self.outsider)

        response = self.assign(str(self.member.pk))

        self.assertEqual(response.status_code, 403)
        self.task.refresh_from_db()
        self.assertIsNone(self.task.assignee)

    def test_self_assignment_is_allowed(self):
        self.client.force_login(self.owner)

        response = self.assign(str(self.owner.pk))

        self.assertEqual(response.status_code, 200, response.content)
        self.task.refresh_from_db()
        self.assertEqual(self.task.assignee, self.owner)

    def test_null_clears_the_assignee(self):
        self.client.force_login(self.owner)
        self.assign(str(self.member.pk))

        response = self.assign(None)

        self.assertEqual(response.status_code, 200, response.content)
        self.task.refresh_from_db()
        self.assertIsNone(self.task.assignee)

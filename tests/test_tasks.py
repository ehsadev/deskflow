from __future__ import annotations

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.activity.models import Activity, Comment
from apps.activity.services import add_comment
from apps.organizations.middleware import SESSION_KEY
from apps.organizations.roles import Role
from apps.tasks.models import Task, TaskStatus
from apps.tasks.services import assign_task, change_task_status, create_task
from apps.tasks.transitions import allowed_targets, can_transition

from .factories import add_member, make_org, make_project, make_task, make_user


class TransitionTableTests(TestCase):
    def test_done_can_only_reopen(self):
        self.assertEqual(allowed_targets(TaskStatus.DONE), [TaskStatus.IN_PROGRESS])

    def test_backlog_cannot_jump_to_done(self):
        self.assertFalse(can_transition(TaskStatus.BACKLOG, TaskStatus.DONE))

    def test_same_status_is_a_noop(self):
        self.assertTrue(can_transition(TaskStatus.TODO, TaskStatus.TODO))

    def test_unknown_status_has_no_transitions(self):
        self.assertEqual(allowed_targets("not-a-status"), [])


class TaskServiceTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)

    def test_creation_records_activity(self):
        task = make_task(self.organization, self.project, self.owner)
        self.assertTrue(Activity.objects.filter(task=task, verb="created").exists())

    def test_valid_transition_updates_status_and_timestamp(self):
        task = make_task(self.organization, self.project, self.owner)
        change_task_status(task=task, new_status=TaskStatus.TODO, actor=self.owner)
        updated = change_task_status(
            task=task, new_status=TaskStatus.IN_PROGRESS, actor=self.owner
        )
        self.assertEqual(updated.status, TaskStatus.IN_PROGRESS)
        self.assertIsNone(updated.completed_at)

    def test_completing_sets_completed_at_and_reopening_clears_it(self):
        task = make_task(self.organization, self.project, self.owner)
        change_task_status(task=task, new_status=TaskStatus.TODO, actor=self.owner)
        change_task_status(
            task=task, new_status=TaskStatus.IN_PROGRESS, actor=self.owner
        )

        done = change_task_status(
            task=task, new_status=TaskStatus.DONE, actor=self.owner
        )
        self.assertIsNotNone(done.completed_at)

        reopened = change_task_status(
            task=task, new_status=TaskStatus.IN_PROGRESS, actor=self.owner
        )
        self.assertIsNone(reopened.completed_at)

    def test_invalid_transition_raises_and_does_not_change_state(self):
        task = make_task(self.organization, self.project, self.owner)
        with self.assertRaises(ValidationError):
            change_task_status(task=task, new_status=TaskStatus.DONE, actor=self.owner)
        task.refresh_from_db()
        self.assertEqual(task.status, TaskStatus.BACKLOG)

    def test_assignee_must_belong_to_organization(self):
        outsider = make_user("outsider@example.com")
        with self.assertRaises(ValidationError):
            create_task(
                organization=self.organization,
                project=self.project,
                title="Cross-tenant assignment",
                actor=self.owner,
                assignee=outsider,
            )

    def test_project_must_belong_to_organization(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign_project = make_project(other_org, other_owner, name="Foreign")

        with self.assertRaises(ValidationError):
            create_task(
                organization=self.organization,
                project=foreign_project,
                title="Wrong project",
                actor=self.owner,
            )

    def test_assign_task_records_activity(self):
        member = make_user("member@example.com")
        add_member(self.organization, member)
        task = make_task(self.organization, self.project, self.owner)

        assign_task(task=task, assignee=member, actor=self.owner)
        task.refresh_from_db()
        self.assertEqual(task.assignee, member)
        self.assertTrue(Activity.objects.filter(task=task, verb="assigned").exists())

    def test_comment_requires_body(self):
        task = make_task(self.organization, self.project, self.owner)
        with self.assertRaises(ValidationError):
            add_comment(
                author=self.owner,
                organization=self.organization,
                body="   ",
                task=task,
            )

    def test_comment_creates_activity(self):
        task = make_task(self.organization, self.project, self.owner)
        comment = add_comment(
            author=self.owner,
            organization=self.organization,
            body="Looks good",
            task=task,
        )
        self.assertTrue(Comment.objects.filter(pk=comment.pk).exists())
        self.assertTrue(Activity.objects.filter(task=task, verb="commented").exists())


class TaskIsolationTests(TestCase):
    def setUp(self):
        self.alice = make_user("alice@example.com")
        self.bob = make_user("bob@example.com")
        self.org_a = make_org("Alpha", self.alice)
        self.org_b = make_org("Beta", self.bob)
        self.project_a = make_project(self.org_a, self.alice)
        self.task_a = make_task(
            self.org_a, self.project_a, self.alice, title="Alpha only"
        )

    def _login_in(self, user, organization):
        self.client.force_login(user)
        session = self.client.session
        session[SESSION_KEY] = str(organization.pk)
        session.save()

    def test_other_organization_cannot_open_task(self):
        self._login_in(self.bob, self.org_b)
        response = self.client.get(
            reverse("tasks:detail", kwargs={"pk": self.task_a.pk})
        )
        self.assertEqual(response.status_code, 404)

    def test_task_list_only_contains_own_organization(self):
        self._login_in(self.bob, self.org_b)
        response = self.client.get(reverse("tasks:list"))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.task_a, response.context["tasks"])

    def test_other_organization_cannot_change_status(self):
        self._login_in(self.bob, self.org_b)
        response = self.client.post(
            reverse("tasks:change_status", kwargs={"pk": self.task_a.pk}),
            {"status": TaskStatus.TODO},
        )
        self.assertEqual(response.status_code, 404)
        self.task_a.refresh_from_db()
        self.assertEqual(self.task_a.status, TaskStatus.BACKLOG)

    def test_member_can_view_task_and_transition(self):
        member = make_user("member@example.com")
        add_member(self.org_a, member, role=Role.MEMBER)
        self._login_in(member, self.org_a)

        response = self.client.get(
            reverse("tasks:detail", kwargs={"pk": self.task_a.pk})
        )
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            reverse("tasks:change_status", kwargs={"pk": self.task_a.pk}),
            {"status": TaskStatus.TODO},
        )
        self.assertEqual(response.status_code, 302)
        self.task_a.refresh_from_db()
        self.assertEqual(self.task_a.status, TaskStatus.TODO)

    def test_invalid_transition_through_view_shows_error_without_change(self):
        self._login_in(self.alice, self.org_a)
        response = self.client.post(
            reverse("tasks:change_status", kwargs={"pk": self.task_a.pk}),
            {"status": TaskStatus.DONE},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.task_a.refresh_from_db()
        self.assertEqual(self.task_a.status, TaskStatus.BACKLOG)


class TaskQueryTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)

    def test_open_excludes_done_and_cancelled(self):
        pending = make_task(
            self.organization, self.project, self.owner, title="pending"
        )
        cancelled = make_task(
            self.organization, self.project, self.owner, title="cancelled"
        )
        change_task_status(
            task=cancelled, new_status=TaskStatus.CANCELLED, actor=self.owner
        )

        open_titles = set(
            Task.objects.for_organization(self.organization)
            .open()
            .values_list("title", flat=True)
        )
        self.assertIn("pending", open_titles)
        self.assertNotIn("cancelled", open_titles)
        self.assertIn(pending.pk, Task.objects.open().values_list("pk", flat=True))

    def test_overdue_property(self):
        from datetime import timedelta

        from django.utils import timezone

        task = make_task(self.organization, self.project, self.owner)
        task.due_date = timezone.localdate() - timedelta(days=2)
        task.status = TaskStatus.TODO
        task.save(update_fields=["due_date", "status"])
        self.assertTrue(task.is_overdue)

        task.status = TaskStatus.DONE
        task.save(update_fields=["status"])
        self.assertFalse(task.is_overdue)

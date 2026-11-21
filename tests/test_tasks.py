from __future__ import annotations

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.activity.models import Activity, Comment
from apps.activity.services import add_comment
from apps.notifications.models import EventType, Notification
from apps.organizations.middleware import SESSION_KEY
from apps.organizations.roles import Role
from apps.projects.models import ProjectStatus
from apps.tasks.forms import TaskForm
from apps.tasks.models import Task, TaskStatus
from apps.tasks.services import (
    assign_task,
    change_task_status,
    create_task,
    update_task,
)
from apps.tasks.transitions import allowed_targets, can_transition

from .factories import (
    add_member,
    add_team_member,
    connect_team,
    make_org,
    make_project,
    make_task,
    make_team,
    make_user,
)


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
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)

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
                team=self.team,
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
                team=self.team,
                title="Wrong project",
                actor=self.owner,
            )

    def test_assign_task_records_activity(self):
        member = make_user("member@example.com")
        add_member(self.organization, member)
        add_team_member(self.team, member)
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

    def test_repeated_assignment_records_one_event_and_notification(self):
        member = make_user("member@example.com")
        add_member(self.organization, member)
        add_team_member(self.team, member)
        task = make_task(self.organization, self.project, self.owner)

        assign_task(task=task, assignee=member, actor=self.owner)
        assign_task(task=task, assignee=member, actor=self.owner)

        self.assertEqual(Activity.objects.filter(task=task, verb="assigned").count(), 1)
        self.assertEqual(
            Notification.objects.filter(
                recipient=member, event_type=EventType.TASK_ASSIGNED
            ).count(),
            1,
        )

    def test_editing_unrelated_fields_never_emits_assignment_events(self):
        task = make_task(self.organization, self.project, self.owner)

        update_task(
            task=task,
            actor=self.owner,
            changes={"description": "More detail", "priority": "high"},
        )

        self.assertFalse(Activity.objects.filter(task=task, verb="assigned").exists())
        self.assertFalse(
            Notification.objects.filter(event_type=EventType.TASK_ASSIGNED).exists()
        )
        self.assertEqual(Activity.objects.filter(task=task, verb="updated").count(), 1)

    def test_unchanged_edit_records_no_activity(self):
        task = make_task(self.organization, self.project, self.owner)
        before = Activity.objects.filter(task=task).count()

        update_task(
            task=task,
            actor=self.owner,
            changes={
                "title": task.title,
                "description": "",
                "project": self.project,
                "priority": "medium",
                "due_date": None,
                "assignee": None,
            },
        )

        self.assertEqual(Activity.objects.filter(task=task).count(), before)

    def test_edit_that_changes_the_assignee_uses_the_assignment_service(self):
        member = make_user("member@example.com")
        add_member(self.organization, member)
        task = make_task(self.organization, self.project, self.owner)
        add_team_member(task.team, member)

        update_task(
            task=task,
            actor=self.owner,
            changes={"title": "Renamed", "assignee": member},
        )

        task.refresh_from_db()
        self.assertEqual(task.assignee, member)
        self.assertEqual(Activity.objects.filter(task=task, verb="assigned").count(), 1)
        self.assertEqual(Activity.objects.filter(task=task, verb="updated").count(), 1)
        self.assertEqual(
            Notification.objects.filter(
                recipient=member, event_type=EventType.TASK_ASSIGNED
            ).count(),
            1,
        )

    def test_invalid_assignee_rolls_back_the_whole_edit(self):
        outsider = make_user("outsider@example.com")
        task = make_task(self.organization, self.project, self.owner)

        with self.assertRaises(ValidationError):
            update_task(
                task=task,
                actor=self.owner,
                changes={"title": "Should not stick", "assignee": outsider},
            )

        task.refresh_from_db()
        self.assertEqual(task.title, "Fix the thing")
        self.assertFalse(Activity.objects.filter(task=task, verb="assigned").exists())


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


class TaskEditWorkflowTests(TestCase):
    """The edit form must use the assignment service, not write the column."""

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.task = make_task(self.organization, self.project, self.owner)
        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)
        add_team_member(self.task.team, self.member)

        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def payload(self, **overrides):
        data = {
            "title": self.task.title,
            "description": self.task.description,
            "project": str(self.project.pk),
            "priority": self.task.priority,
            "assignee": "",
            "due_date": "",
        }
        data.update(overrides)
        return data

    def edit_url(self):
        return reverse("tasks:update", kwargs={"pk": self.task.pk})

    def assigned_activity(self):
        return Activity.objects.filter(task=self.task, verb="assigned")

    def test_form_assignment_records_activity_and_notification_once(self):
        response = self.client.post(
            self.edit_url(),
            self.payload(assignee=str(self.member.pk), title="Renamed"),
        )

        self.assertEqual(response.status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.assignee, self.member)
        self.assertEqual(self.task.title, "Renamed")
        self.assertEqual(self.assigned_activity().count(), 1)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.member, event_type=EventType.TASK_ASSIGNED
            ).count(),
            1,
        )

    def test_editing_again_with_the_same_assignee_does_not_duplicate_events(self):
        self.client.post(
            self.edit_url(),
            self.payload(assignee=str(self.member.pk), title="First"),
        )
        self.client.post(
            self.edit_url(),
            self.payload(assignee=str(self.member.pk), title="Second"),
        )

        self.assertEqual(self.assigned_activity().count(), 1)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.member, event_type=EventType.TASK_ASSIGNED
            ).count(),
            1,
        )

    def test_foreign_assignee_is_rejected_without_partial_edits(self):
        outsider = make_user("outsider@example.com")

        response = self.client.post(
            self.edit_url(),
            self.payload(assignee=str(outsider.pk), title="Should not stick"),
        )

        self.assertEqual(response.status_code, 200)
        self.task.refresh_from_db()
        self.assertIsNone(self.task.assignee)
        self.assertNotEqual(self.task.title, "Should not stick")
        self.assertFalse(self.assigned_activity().exists())


class TaskClosedProjectTests(TestCase):
    """Closed projects keep existing tasks editable but accept no new ones."""

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.task = make_task(self.organization, self.project, self.owner)
        self.login()

    def login(self):
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def set_status(self, project, status):
        project.status = status
        project.save(update_fields=["status", "updated_at"])

    def payload(self, **overrides):
        data = {
            "title": self.task.title,
            "description": self.task.description,
            "project": str(self.project.pk),
            "priority": self.task.priority,
            "assignee": "",
            "due_date": "",
        }
        data.update(overrides)
        return data

    def test_existing_task_stays_editable_in_a_closed_project(self):
        for status in (ProjectStatus.COMPLETED, ProjectStatus.ARCHIVED):
            with self.subTest(status=status):
                self.set_status(self.project, status)
                response = self.client.post(
                    reverse("tasks:update", kwargs={"pk": self.task.pk}),
                    self.payload(title=f"Edited while {status}"),
                )

                self.assertEqual(response.status_code, 302)
                self.task.refresh_from_db()
                self.assertEqual(self.task.title, f"Edited while {status}")

    def test_edit_form_keeps_the_current_closed_project_selectable(self):
        self.set_status(self.project, ProjectStatus.COMPLETED)

        response = self.client.get(reverse("tasks:update", kwargs={"pk": self.task.pk}))

        self.assertEqual(response.status_code, 200)
        self.assertIn(self.project, response.context["form"].fields["project"].queryset)

    def test_create_form_does_not_offer_closed_projects(self):
        self.set_status(self.project, ProjectStatus.ARCHIVED)

        form = TaskForm(
            data={
                "title": "New",
                "description": "",
                "project": str(self.project.pk),
                "priority": "medium",
                "assignee": "",
                "due_date": "",
            },
            organization=self.organization,
        )

        self.assertFalse(form.is_valid())
        self.assertIn("project", form.errors)

    def test_service_rejects_new_tasks_in_closed_projects(self):
        for status in (ProjectStatus.COMPLETED, ProjectStatus.ARCHIVED):
            with self.subTest(status=status):
                self.set_status(self.project, status)
                with self.assertRaises(ValidationError):
                    create_task(
                        organization=self.organization,
                        project=self.project,
                        team=make_team(self.organization, creator=self.owner),
                        title="Should not be created",
                        actor=self.owner,
                    )

    def test_task_cannot_be_moved_into_another_closed_project(self):
        closed = make_project(self.organization, self.owner, name="Closed")
        self.set_status(closed, ProjectStatus.ARCHIVED)

        response = self.client.post(
            reverse("tasks:update", kwargs={"pk": self.task.pk}),
            self.payload(project=str(closed.pk), title="Moved"),
        )

        self.assertEqual(response.status_code, 200)
        self.task.refresh_from_db()
        self.assertEqual(self.task.project, self.project)
        self.assertNotEqual(self.task.title, "Moved")

    def test_creating_from_the_view_in_a_closed_project_creates_nothing(self):
        self.set_status(self.project, ProjectStatus.COMPLETED)

        response = self.client.post(
            reverse("tasks:create"),
            {
                "title": "Blocked",
                "description": "",
                "project": str(self.project.pk),
                "priority": "medium",
                "assignee": "",
                "due_date": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Task.objects.filter(title="Blocked").exists())

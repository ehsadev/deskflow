"""Phase 5 acceptance tests: visibility schema and the assertion-only backfill.

Covers migration plan §7.3. The model tests write through the ORM's ``update()``
or ``create()`` and assert the database error, so each CHECK is proven by
PostgreSQL rather than by Django validation or by ``full_clean()``. The migration
tests use historical models only, exactly like the migrations themselves, and
leave the test database at the graph's leaf nodes.
"""

from __future__ import annotations

import uuid

from django.db import IntegrityError, connection, transaction
from django.db.migrations import RunPython
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import CASCADE
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from apps.activity.admin import ActivityAdmin, CommentAdmin
from apps.activity.models import Activity, ActivityVerb, Comment
from apps.notifications.models import EventType, Notification
from apps.tasks.admin import TaskAdmin
from apps.tasks.models import Task

from .factories import make_org, make_project, make_task, make_team, make_user

TASK_SCHEMA_STATE = ("tasks", "0004_visibility")
TASK_BACKFILL_STATE = ("tasks", "0005_visibility_backfill")
ACTIVITY_SCHEMA_STATE = ("activity", "0003_visibility")
ACTIVITY_BACKFILL_STATE = ("activity", "0004_visibility_backfill")
NOTIFICATION_SCHEMA_STATE = ("notifications", "0003_audience_and_reference")


class VisibilityTestCase(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        self.task = make_task(self.organization, self.project, self.owner)


# --- Task --------------------------------------------------------------------


class TaskVisibilityTests(VisibilityTestCase):
    def test_defaults_are_internal_and_unpublished(self):
        task = Task.objects.get(pk=self.task.pk)

        self.assertEqual(task.visibility, "internal")
        self.assertIsNone(task.published_at)
        self.assertIsNone(task.published_by)
        self.assertEqual(task.client_title, "")
        self.assertEqual(task.client_summary, "")

    def test_client_visibility_requires_a_publication_timestamp(self):
        with (
            self.assertRaisesMessage(IntegrityError, "task_publication_consistent"),
            transaction.atomic(),
        ):
            Task.objects.filter(pk=self.task.pk).update(
                visibility="client", client_title="Client title"
            )

    def test_publication_timestamp_requires_client_visibility(self):
        with (
            self.assertRaisesMessage(IntegrityError, "task_publication_consistent"),
            transaction.atomic(),
        ):
            Task.objects.filter(pk=self.task.pk).update(published_at=timezone.now())

    def test_a_publisher_requires_client_visibility(self):
        with (
            self.assertRaisesMessage(IntegrityError, "task_publication_consistent"),
            transaction.atomic(),
        ):
            Task.objects.filter(pk=self.task.pk).update(published_by=self.owner)

    def test_published_task_requires_a_client_title(self):
        with (
            self.assertRaisesMessage(IntegrityError, "task_publication_consistent"),
            transaction.atomic(),
        ):
            Task.objects.filter(pk=self.task.pk).update(
                visibility="client", published_at=timezone.now()
            )

    def test_valid_client_publication_is_stored(self):
        published = timezone.now()
        Task.objects.filter(pk=self.task.pk).update(
            visibility="client",
            published_at=published,
            published_by=self.owner,
            client_title="Client-visible title",
            client_summary="What the client reads.",
        )

        task = Task.objects.get(pk=self.task.pk)
        self.assertEqual(task.visibility, "client")
        self.assertEqual(task.published_at, published)
        self.assertEqual(task.published_by_id, self.owner.pk)
        self.assertEqual(task.client_title, "Client-visible title")
        self.assertEqual(task.client_summary, "What the client reads.")

    def test_project_visibility_is_valid_without_publication(self):
        Task.objects.filter(pk=self.task.pk).update(visibility="project")

        task = Task.objects.get(pk=self.task.pk)
        self.assertEqual(task.visibility, "project")
        self.assertIsNone(task.published_at)

    def test_database_rejects_an_unknown_visibility_value(self):
        with (
            self.assertRaisesMessage(IntegrityError, "task_visibility_valid"),
            transaction.atomic(),
        ):
            Task.objects.filter(pk=self.task.pk).update(visibility="secret")

    def test_index_exists_with_the_approved_name_and_fields(self):
        with connection.cursor() as cursor:
            constraints = connection.introspection.get_constraints(
                cursor, Task._meta.db_table
            )

        self.assertIn("task_visibility_idx", constraints)
        index = constraints["task_visibility_idx"]
        self.assertEqual(index["columns"], ["visibility", "published_at"])
        self.assertTrue(index["index"])


# --- Comment -----------------------------------------------------------------


class CommentVisibilityTests(VisibilityTestCase):
    def _comment(self, **overrides):
        values = {
            "organization": self.organization,
            "author": self.owner,
            "body": "Looks good to me.",
            "task": self.task,
        }
        values.update(overrides)
        return Comment.objects.create(**values)

    def test_defaults_are_internal_and_unpublished(self):
        comment = self._comment()

        self.assertEqual(comment.visibility, "internal")
        self.assertIsNone(comment.published_at)
        self.assertIsNone(comment.published_by)

    def test_database_rejects_an_unknown_visibility_value(self):
        comment = self._comment()

        with (
            self.assertRaisesMessage(IntegrityError, "comment_visibility_valid"),
            transaction.atomic(),
        ):
            Comment.objects.filter(pk=comment.pk).update(visibility="secret")

    def test_client_visibility_requires_a_publication_timestamp(self):
        comment = self._comment()

        with (
            self.assertRaisesMessage(IntegrityError, "comment_publication_consistent"),
            transaction.atomic(),
        ):
            Comment.objects.filter(pk=comment.pk).update(visibility="client")

    def test_internal_visibility_rejects_a_publication_timestamp(self):
        comment = self._comment()

        with (
            self.assertRaisesMessage(IntegrityError, "comment_publication_consistent"),
            transaction.atomic(),
        ):
            Comment.objects.filter(pk=comment.pk).update(published_at=timezone.now())

    def test_internal_visibility_rejects_a_publisher(self):
        comment = self._comment()

        with (
            self.assertRaisesMessage(IntegrityError, "comment_publication_consistent"),
            transaction.atomic(),
        ):
            Comment.objects.filter(pk=comment.pk).update(published_by=self.owner)

    def test_client_visibility_needs_no_title_column(self):
        published = timezone.now()
        comment = self._comment()

        Comment.objects.filter(pk=comment.pk).update(
            visibility="client", published_at=published, published_by=self.owner
        )

        comment = Comment.objects.get(pk=comment.pk)
        self.assertEqual(comment.visibility, "client")
        self.assertEqual(comment.published_at, published)
        self.assertEqual(comment.published_by_id, self.owner.pk)

    def test_target_constraint_still_requires_exactly_one_parent(self):
        with (
            self.assertRaisesMessage(IntegrityError, "comment_has_exactly_one_target"),
            transaction.atomic(),
        ):
            self._comment(task=None)

    def test_body_constraint_still_rejects_an_empty_body(self):
        with (
            self.assertRaisesMessage(IntegrityError, "comment_body_not_empty"),
            transaction.atomic(),
        ):
            self._comment(body="")


# --- Activity ----------------------------------------------------------------


class ActivityVisibilityTests(VisibilityTestCase):
    def _activity(self, **overrides):
        values = {
            "organization": self.organization,
            "actor": self.owner,
            "verb": ActivityVerb.CREATED,
            "summary": "created the task",
            "task": self.task,
        }
        values.update(overrides)
        return Activity.objects.create(**values)

    def test_defaults_are_not_client_visible_with_an_empty_summary(self):
        activity = self._activity()

        self.assertFalse(activity.is_client_visible)
        self.assertEqual(activity.client_summary, "")

    def test_client_summary_is_not_nullable(self):
        self.assertFalse(Activity._meta.get_field("client_summary").null)
        self.assertFalse(Activity._meta.get_field("is_client_visible").null)

    def test_client_visibility_can_be_recorded_on_an_existing_row(self):
        activity = self._activity()

        Activity.objects.filter(pk=activity.pk).update(
            is_client_visible=True, client_summary="Moved to review."
        )

        activity = Activity.objects.get(pk=activity.pk)
        self.assertTrue(activity.is_client_visible)
        self.assertEqual(activity.client_summary, "Moved to review.")


# --- Notification ------------------------------------------------------------


class NotificationAudienceTests(VisibilityTestCase):
    def _notification(self, **overrides):
        values = {
            "recipient": self.owner,
            "event_type": EventType.CHANNEL_TEST,
            "title": "Hello",
        }
        values.update(overrides)
        return Notification.objects.create(**values)

    def test_defaults_are_internal_safe_and_unreferenced(self):
        notification = self._notification()

        self.assertEqual(notification.audience, "internal")
        self.assertEqual(notification.object_type, "")
        self.assertIsNone(notification.object_id)
        self.assertTrue(notification.payload_safe)

    def test_database_rejects_an_unknown_audience_value(self):
        notification = self._notification()

        with (
            self.assertRaisesMessage(IntegrityError, "notification_audience_valid"),
            transaction.atomic(),
        ):
            Notification.objects.filter(pk=notification.pk).update(audience="public")

    def test_empty_object_type_remains_insertable(self):
        notification = self._notification(object_type="")

        self.assertEqual(Notification.objects.get(pk=notification.pk).object_type, "")

    def test_object_type_accepts_a_known_reference_kind(self):
        notification = self._notification(object_type="task")

        self.assertEqual(
            Notification.objects.get(pk=notification.pk).object_type, "task"
        )

    def test_object_id_accepts_uuid_and_null(self):
        reference = uuid.uuid4()
        referenced = self._notification(object_type="task", object_id=reference)
        unreferenced = self._notification()

        self.assertEqual(
            Notification.objects.get(pk=referenced.pk).object_id, reference
        )
        self.assertIsNone(Notification.objects.get(pk=unreferenced.pk).object_id)

    def test_existing_task_and_ticket_references_are_unchanged(self):
        for name in ("task", "ticket"):
            field = Notification._meta.get_field(name)
            self.assertTrue(field.null)
            self.assertIs(field.remote_field.on_delete, CASCADE)
            self.assertEqual(field.remote_field.related_name, "notifications")

        notification = self._notification(task=self.task)
        self.assertEqual(
            Notification.objects.get(pk=notification.pk).task_id, self.task.pk
        )

    def test_payload_safe_can_be_cleared_for_a_legacy_row(self):
        notification = self._notification()

        Notification.objects.filter(pk=notification.pk).update(payload_safe=False)

        self.assertFalse(Notification.objects.get(pk=notification.pk).payload_safe)


# --- Admin boundary ----------------------------------------------------------


class PublicationAdminTests(TestCase):
    def test_publication_state_is_read_only_in_the_admin(self):
        for model_admin, fields in (
            (TaskAdmin, ("visibility", "published_at", "published_by")),
            (CommentAdmin, ("visibility", "published_at", "published_by")),
            (ActivityAdmin, ("is_client_visible", "client_summary")),
        ):
            for field in fields:
                self.assertIn(field, model_admin.readonly_fields)


# --- Migrations --------------------------------------------------------------


class VisibilityMigrationTestCase(TransactionTestCase):
    """Shared migration plumbing; each subclass names its own app."""

    def _migrate(self, nodes):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(nodes)

    def _leaf_nodes(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        return executor.loader.graph.leaf_nodes()

    def _historical(self, node):
        return MigrationLoader(connection).project_state(node).apps

    def _recorded(self, node):
        app_label, name = node
        return (
            MigrationRecorder(connection)
            .migration_qs.filter(app=app_label, name=name)
            .exists()
        )


class TaskVisibilityMigrationTests(VisibilityMigrationTestCase):
    def setUp(self):
        self._migrate([TASK_SCHEMA_STATE])
        self.historical = self._historical(TASK_SCHEMA_STATE)
        self.Organization = self.historical.get_model("organizations", "Organization")
        self.Project = self.historical.get_model("projects", "Project")
        self.Task = self.historical.get_model("tasks", "Task")

    def tearDown(self):
        # The guard must see the dataset the schema produced, so remove the rows
        # a test created for its own purposes before migrating back to the leaf
        # nodes (which re-runs the guard).
        self.Task.objects.all().delete()
        self._migrate(self._leaf_nodes())

    def _task(self, **overrides):
        organization = self.Organization.objects.create(
            name="Acme", slug=f"acme-{uuid.uuid4().hex[:8]}", description=""
        )
        project = self.Project.objects.create(
            organization_id=organization.pk, name="Apollo"
        )
        values = {
            "organization_id": organization.pk,
            "project_id": project.pk,
            "title": "Legacy task",
        }
        values.update(overrides)
        return self.Task.objects.create(**values)

    def test_guard_passes_on_the_dataset_the_schema_left(self):
        task = self._task()

        self._migrate([TASK_BACKFILL_STATE])

        self.assertTrue(self._recorded(TASK_BACKFILL_STATE))
        row = (
            self._historical(TASK_BACKFILL_STATE)
            .get_model("tasks", "Task")
            .objects.get(pk=task.pk)
        )
        self.assertEqual(row.visibility, "internal")
        self.assertIsNone(row.published_at)
        self.assertIsNone(row.published_by_id)
        self.assertEqual(row.client_title, "")
        self.assertEqual(row.client_summary, "")

    def test_guard_fails_loudly_on_already_published_content(self):
        self._task(
            visibility="client",
            published_at=timezone.now(),
            client_title="Client-visible",
        )

        with self.assertRaisesMessage(RuntimeError, TASK_BACKFILL_STATE[1]):
            self._migrate([TASK_BACKFILL_STATE])

        self.assertFalse(self._recorded(TASK_BACKFILL_STATE))

    def test_guard_reports_the_offending_row(self):
        task = self._task(visibility="project")

        with self.assertRaises(RuntimeError) as caught:
            self._migrate([TASK_BACKFILL_STATE])

        message = str(caught.exception)
        self.assertIn("non_internal_visibility=1", message)
        self.assertIn(f"id={task.pk}", message)
        self.assertIn("tasks/0004", message)

    def test_reverse_writes_nothing(self):
        task = self._task()
        self._migrate([TASK_BACKFILL_STATE])
        Task = self._historical(TASK_BACKFILL_STATE).get_model("tasks", "Task")
        published = timezone.now()
        Task.objects.filter(pk=task.pk).update(
            visibility="client",
            published_at=published,
            client_title="Client-visible",
        )

        self._migrate([TASK_SCHEMA_STATE])

        row = (
            self._historical(TASK_SCHEMA_STATE)
            .get_model("tasks", "Task")
            .objects.get(pk=task.pk)
        )
        self.assertEqual(row.visibility, "client")
        self.assertEqual(row.published_at, published)
        self.assertEqual(row.client_title, "Client-visible")


class ActivityVisibilityMigrationTests(VisibilityMigrationTestCase):
    def setUp(self):
        self._migrate([ACTIVITY_SCHEMA_STATE])
        self.historical = self._historical(ACTIVITY_SCHEMA_STATE)
        self.Organization = self.historical.get_model("organizations", "Organization")
        self.User = self.historical.get_model("accounts", "User")
        self.Ticket = self.historical.get_model("tickets", "Ticket")
        self.Comment = self.historical.get_model("activity", "Comment")
        self.Activity = self.historical.get_model("activity", "Activity")

    def tearDown(self):
        self.Comment.objects.all().delete()
        self.Activity.objects.all().delete()
        self._migrate(self._leaf_nodes())

    def _organization(self):
        return self.Organization.objects.create(
            name="Acme", slug=f"acme-{uuid.uuid4().hex[:8]}", description=""
        )

    def _ticket(self, organization):
        # A comment needs exactly one parent (design §10.2d). A ticket keeps the
        # test independent of the tasks migration state, which a partial
        # ``migrate`` target does not rewind for another app.
        requester = self.User.objects.create(
            email=f"requester-{uuid.uuid4().hex[:8]}@example.com", password="x"
        )
        return self.Ticket.objects.create(
            organization_id=organization.pk,
            number=1,
            subject="Printer is on fire",
            requester_id=requester.pk,
        )

    def _comment(self, **overrides):
        organization = self._organization()
        values = {
            "organization_id": organization.pk,
            "body": "Looks good to me.",
            "ticket_id": self._ticket(organization).pk,
        }
        values.update(overrides)
        return self.Comment.objects.create(**values)

    def _activity(self, **overrides):
        organization = self._organization()
        values = {
            "organization_id": organization.pk,
            "verb": "created",
            "summary": "created the task",
        }
        values.update(overrides)
        return self.Activity.objects.create(**values)

    def test_guard_passes_on_the_dataset_the_schema_left(self):
        comment = self._comment()
        activity = self._activity()

        self._migrate([ACTIVITY_BACKFILL_STATE])

        self.assertTrue(self._recorded(ACTIVITY_BACKFILL_STATE))
        historical = self._historical(ACTIVITY_BACKFILL_STATE)
        comment_row = historical.get_model("activity", "Comment").objects.get(
            pk=comment.pk
        )
        activity_row = historical.get_model("activity", "Activity").objects.get(
            pk=activity.pk
        )
        self.assertEqual(comment_row.visibility, "internal")
        self.assertIsNone(comment_row.published_at)
        self.assertIsNone(comment_row.published_by_id)
        self.assertFalse(activity_row.is_client_visible)
        self.assertEqual(activity_row.client_summary, "")

    def test_guard_fails_loudly_on_a_published_comment(self):
        self._comment(
            visibility="client",
            published_at=timezone.now(),
        )

        with self.assertRaisesMessage(RuntimeError, ACTIVITY_BACKFILL_STATE[1]):
            self._migrate([ACTIVITY_BACKFILL_STATE])

        self.assertFalse(self._recorded(ACTIVITY_BACKFILL_STATE))

    def test_guard_fails_loudly_on_client_visible_activity(self):
        self._activity(is_client_visible=True)

        with self.assertRaisesMessage(RuntimeError, ACTIVITY_BACKFILL_STATE[1]):
            self._migrate([ACTIVITY_BACKFILL_STATE])

        self.assertFalse(self._recorded(ACTIVITY_BACKFILL_STATE))

    def test_guard_message_names_the_offending_models(self):
        activity = self._activity(is_client_visible=True)

        with self.assertRaises(RuntimeError) as caught:
            self._migrate([ACTIVITY_BACKFILL_STATE])

        message = str(caught.exception)
        self.assertIn("activity_client_visible=1", message)
        self.assertIn(f"id={activity.pk}", message)
        self.assertIn("activity/0003", message)

    def test_reverse_writes_nothing(self):
        comment = self._comment()
        self._migrate([ACTIVITY_BACKFILL_STATE])
        Comment = self._historical(ACTIVITY_BACKFILL_STATE).get_model(
            "activity", "Comment"
        )
        published = timezone.now()
        Comment.objects.filter(pk=comment.pk).update(
            visibility="client", published_at=published
        )

        self._migrate([ACTIVITY_SCHEMA_STATE])

        row = (
            self._historical(ACTIVITY_SCHEMA_STATE)
            .get_model("activity", "Comment")
            .objects.get(pk=comment.pk)
        )
        self.assertEqual(row.visibility, "client")
        self.assertEqual(row.published_at, published)


class VisibilityMigrationGraphTests(TestCase):
    def setUp(self):
        self.loader = MigrationLoader(connection)
        self.loader.build_graph()

    def test_each_backfill_depends_on_its_schema_step(self):
        self.assertIn(
            TASK_SCHEMA_STATE,
            self.loader.disk_migrations[TASK_BACKFILL_STATE].dependencies,
        )
        self.assertIn(
            ACTIVITY_SCHEMA_STATE,
            self.loader.disk_migrations[ACTIVITY_BACKFILL_STATE].dependencies,
        )

    def test_each_backfill_reverse_is_a_noop(self):
        for node in (TASK_BACKFILL_STATE, ACTIVITY_BACKFILL_STATE):
            operations = self.loader.disk_migrations[node].operations
            self.assertEqual(len(operations), 1)
            self.assertIsInstance(operations[0], RunPython)
            self.assertEqual(operations[0].reverse_code, RunPython.noop)

    def test_new_migrations_are_leaf_nodes(self):
        leaves = set(self.loader.graph.leaf_nodes())

        self.assertIn(TASK_BACKFILL_STATE, leaves)
        self.assertIn(ACTIVITY_BACKFILL_STATE, leaves)
        self.assertIn(NOTIFICATION_SCHEMA_STATE, leaves)

    def test_migration_graph_is_acyclic(self):
        for node in self.loader.graph.node_map:
            self.assertEqual(self.loader.graph.forwards_plan(node)[-1], node)

"""Operational administration pages (`/admin/ops/`).

Covered here, deliberately in this order:

* access — the pages are staff-only read-only surfaces, and non-staff users get
  the same treatment from the decorator as they would from any admin view;
* correctness — the figures are asserted as values, not as SQL, because a fast
  page can still be wrong (that lesson is recorded in `test_dashboard.py`);
* shapes — every page renders against an empty database;
* filters and pagination — including that a filter changes what the table
  contains, not just the query string;
* query counts — exact, at two data volumes, so an N+1 cannot hide behind
  pagination.
"""

from __future__ import annotations

from datetime import timedelta

from django.contrib import admin as django_admin
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.activity.models import Activity, ActivityVerb
from apps.activity.services import record_activity
from apps.notifications.models import (
    Channel,
    DeliveryStatus,
    EventType,
    Notification,
    NotificationDelivery,
)
from apps.tasks.models import Task, TaskStatus
from apps.tickets.models import Ticket, TicketStatus

from .factories import (
    add_member,
    make_org,
    make_project,
    make_task,
    make_ticket,
    make_user,
)

TODAY = timezone.localdate()


def admin_urls() -> list[str]:
    return [
        reverse("admin_ops:overview"),
        reverse("admin_ops:task_report"),
        reverse("admin_ops:ticket_report"),
        reverse("admin_ops:delivery_report"),
        reverse("admin_ops:help_index"),
        reverse("admin_ops:help_page", args=["users-and-organizations"]),
        reverse("admin_ops:help_page", args=["tasks-and-tickets"]),
        reverse("admin_ops:help_page", args=["notification-troubleshooting"]),
        reverse("admin_ops:help_page", args=["precautions"]),
    ]


def place_task(organization, project, actor, title, status, *, assignee=None, due=None):
    """Create a task and settle it into `status` / `due`.

    `update()` is fixture placement, not a lifecycle move: the transition table
    governs what a user may do, while a test needs exact states.
    """
    task = make_task(organization, project, actor, title=title, assignee=assignee)
    Task.objects.filter(pk=task.pk).update(status=status, due_date=due)
    return task


def place_ticket(organization, requester, subject, status, *, assignee=None):
    ticket = make_ticket(organization, requester, subject=subject, assignee=assignee)
    Ticket.objects.filter(pk=ticket.pk).update(status=status)
    return ticket


def make_delivery(notification, channel, status, **extra) -> NotificationDelivery:
    return NotificationDelivery.objects.create(
        notification=notification, channel=channel, status=status, **extra
    )


def add_notification(recipient, organization, title: str) -> Notification:
    return Notification.objects.create(
        recipient=recipient,
        organization=organization,
        event_type=EventType.TASK_ASSIGNED,
        title=title,
    )


def add_delivery(recipient, organization, channel, status, **extra):
    """A delivery on its own notification, respecting the one-per-channel rule."""
    return make_delivery(
        add_notification(recipient, organization, f"bulk {channel} {status}"),
        channel,
        status,
        **extra,
    )


class AdminOpsFixture(TestCase):
    """Two tenants, every task status, every ticket status, all delivery states."""

    @classmethod
    def setUpTestData(cls):
        cls.staff = make_user("staff@example.com", is_staff=True)
        cls.superuser = make_user("root@example.com", is_staff=True, is_superuser=True)

        cls.owner = make_user("owner@example.com")
        cls.member = make_user("member@example.com")
        cls.organization = make_org("Acme", cls.owner)
        add_member(cls.organization, cls.member)
        cls.project = make_project(cls.organization, cls.owner)

        cls.other_owner = make_user("other@example.com")
        cls.other_organization = make_org("Globex", cls.other_owner)
        cls.other_project = make_project(cls.other_organization, cls.other_owner)

        cls.inactive_user = make_user("gone@example.com", is_active=False)

        # Acme: five open statuses (one of them overdue) plus done.
        place_task(
            cls.organization, cls.project, cls.owner, "acme-backlog", TaskStatus.BACKLOG
        )
        place_task(
            cls.organization,
            cls.project,
            cls.owner,
            "acme-todo-overdue",
            TaskStatus.TODO,
            assignee=cls.member,
            due=TODAY - timedelta(days=2),
        )
        place_task(
            cls.organization,
            cls.project,
            cls.owner,
            "acme-in-progress",
            TaskStatus.IN_PROGRESS,
            assignee=cls.member,
            due=TODAY + timedelta(days=3),
        )
        place_task(
            cls.organization,
            cls.project,
            cls.owner,
            "acme-blocked",
            TaskStatus.BLOCKED,
            assignee=cls.member,
        )
        place_task(
            cls.organization,
            cls.project,
            cls.owner,
            "acme-in-review",
            TaskStatus.IN_REVIEW,
            assignee=cls.member,
        )
        place_task(
            cls.organization,
            cls.project,
            cls.owner,
            "acme-done",
            TaskStatus.DONE,
            assignee=cls.owner,
        )

        # Globex: one open, one done.
        place_task(
            cls.other_organization,
            cls.other_project,
            cls.other_owner,
            "globex-todo",
            TaskStatus.TODO,
            assignee=cls.other_owner,
        )
        place_task(
            cls.other_organization,
            cls.other_project,
            cls.other_owner,
            "globex-done",
            TaskStatus.DONE,
            assignee=cls.other_owner,
        )

        # Tickets: Acme 1 open of 3, Globex 2 open of 2 (one unassigned).
        place_ticket(
            cls.organization,
            cls.owner,
            "acme-open",
            TicketStatus.OPEN,
            assignee=cls.owner,
        )
        place_ticket(
            cls.organization, cls.owner, "acme-resolved", TicketStatus.RESOLVED
        )
        place_ticket(cls.organization, cls.owner, "acme-closed", TicketStatus.CLOSED)
        place_ticket(
            cls.other_organization, cls.other_owner, "globex-open", TicketStatus.OPEN
        )
        place_ticket(
            cls.other_organization,
            cls.other_owner,
            "globex-waiting",
            TicketStatus.WAITING_ON_REQUESTER,
            assignee=cls.other_owner,
        )

        # Task and ticket services notify assignees, so the fixture already holds
        # notifications and deliveries. Clear them: the report assertions below
        # are about an exact, known set of rows.
        NotificationDelivery.objects.all().delete()
        Notification.objects.all().delete()

        cls.notification = Notification.objects.create(
            recipient=cls.member,
            organization=cls.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Assigned to you",
        )
        cls.read_notification = Notification.objects.create(
            recipient=cls.member,
            organization=cls.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Already seen",
            is_read=True,
        )
        make_delivery(cls.notification, Channel.IN_APP, DeliveryStatus.SENT)
        make_delivery(
            cls.notification,
            Channel.WEB_PUSH,
            DeliveryStatus.FAILED,
            attempts=5,
            last_error="endpoint gone",
        )
        make_delivery(cls.notification, Channel.TELEGRAM, DeliveryStatus.PENDING)
        make_delivery(cls.read_notification, Channel.WHATSAPP, DeliveryStatus.SKIPPED)
        make_delivery(cls.read_notification, Channel.IN_APP, DeliveryStatus.SENT)

    def login_staff(self) -> None:
        self.client.force_login(self.staff)


class AccessControlTests(AdminOpsFixture):
    def test_anonymous_visitors_are_sent_to_the_admin_login(self):
        for url in admin_urls():
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("admin:login"), response["Location"])
                self.assertIn("next=", response["Location"])

    def test_authenticated_non_staff_users_are_refused(self):
        self.client.force_login(self.owner)
        for url in admin_urls():
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("admin:login"), response["Location"])

    def test_inactive_staff_are_refused(self):
        self.staff.is_active = False
        self.staff.save(update_fields=["is_active"])
        response = self.client.get(reverse("admin_ops:overview"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("admin:login"), response["Location"])

    def test_staff_can_open_every_page(self):
        self.login_staff()
        for url in admin_urls():
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200, url)

    def test_pages_are_read_only(self):
        # Not a CSRF question: there is nothing to protect, because the views
        # accept no state-changing method at all.
        self.login_staff()
        for url in admin_urls():
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, {}).status_code, 405)

    def test_unknown_help_page_is_not_found(self):
        self.login_staff()
        response = self.client.get(reverse("admin_ops:help_page", args=["nope"]))
        self.assertEqual(response.status_code, 404)

    def test_admin_site_still_owns_its_own_urls(self):
        # The ops include must not shadow `/admin/` itself.
        self.client.force_login(self.superuser)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)
        # And an anonymous visitor still gets the admin login page.
        self.client.logout()
        self.assertEqual(self.client.get(reverse("admin:login")).status_code, 200)


class OverviewMetricTests(AdminOpsFixture):
    def overview_context(self, query: str = "") -> dict:
        self.login_staff()
        response = self.client.get(reverse("admin_ops:overview") + query)
        self.assertEqual(response.status_code, 200)
        return response.context

    def test_user_and_organization_totals(self):
        context = self.overview_context()
        self.assertEqual(context["user_totals"]["total"], 6)
        self.assertEqual(context["user_totals"]["active"], 5)
        self.assertEqual(context["user_totals"]["staff"], 2)
        self.assertEqual(context["organization_totals"]["total"], 2)
        self.assertEqual(context["organization_totals"]["active"], 2)

    def test_task_totals_count_backlog_as_open(self):
        context = self.overview_context()
        self.assertEqual(context["task_totals"]["total"], 8)
        self.assertEqual(context["task_totals"]["open"], 6)
        self.assertEqual(context["task_totals"]["unassigned_open"], 1)
        self.assertEqual(context["task_totals"]["overdue"], 1)

    def test_ticket_totals(self):
        context = self.overview_context()
        self.assertEqual(context["ticket_totals"]["total"], 5)
        self.assertEqual(context["ticket_totals"]["open"], 3)
        self.assertEqual(context["ticket_totals"]["unassigned_open"], 1)

    def test_notification_and_delivery_totals(self):
        context = self.overview_context()
        self.assertEqual(context["notification_totals"]["total"], 2)
        self.assertEqual(context["notification_totals"]["unread"], 1)
        self.assertEqual(context["delivery_totals"]["sent"], 2)
        self.assertEqual(context["delivery_totals"]["failed"], 1)
        self.assertEqual(context["delivery_totals"]["skipped"], 1)
        # The telegram row is pending with a next attempt in the past.
        self.assertEqual(context["delivery_totals"]["pending"], 1)
        self.assertEqual(context["delivery_totals"]["due"], 1)

    def test_task_breakdown_lists_every_status(self):
        rows = {
            row["value"]: row["total"]
            for row in self.overview_context()["task_breakdown"]
        }
        self.assertEqual(len(rows), len(TaskStatus.choices))
        self.assertEqual(rows[TaskStatus.BACKLOG], 1)
        self.assertEqual(rows[TaskStatus.TODO], 2)
        self.assertEqual(rows[TaskStatus.IN_PROGRESS], 1)
        self.assertEqual(rows[TaskStatus.BLOCKED], 1)
        self.assertEqual(rows[TaskStatus.IN_REVIEW], 1)
        self.assertEqual(rows[TaskStatus.DONE], 2)
        self.assertEqual(rows[TaskStatus.CANCELLED], 0)
        self.assertEqual(sum(rows.values()), 8)

    def test_project_and_ticket_breakdowns(self):
        context = self.overview_context()
        projects = {row["value"]: row["total"] for row in context["project_breakdown"]}
        self.assertEqual(projects["planned"], 2)
        self.assertEqual(projects["archived"], 0)
        self.assertEqual(len(projects), 5)

        tickets = {row["value"]: row["total"] for row in context["ticket_breakdown"]}
        self.assertEqual(tickets[TicketStatus.OPEN], 2)
        self.assertEqual(tickets[TicketStatus.IN_PROGRESS], 0)
        self.assertEqual(tickets[TicketStatus.WAITING_ON_REQUESTER], 1)
        self.assertEqual(tickets[TicketStatus.RESOLVED], 1)
        self.assertEqual(tickets[TicketStatus.CLOSED], 1)
        self.assertEqual(sum(tickets.values()), 5)

    def test_overview_renders_its_figures_and_the_admin_chrome(self):
        self.login_staff()
        response = self.client.get(reverse("admin_ops:overview"))

        self.assertContains(response, "Operational overview")
        self.assertContains(response, "Open tasks")
        self.assertContains(response, "Failed deliveries")
        self.assertContains(response, reverse("admin_ops:delivery_report"))
        self.assertContains(response, "Recent activity")

    def test_recent_activity_is_capped_and_newest_first(self):
        for index in range(12):
            record_activity(
                organization=self.organization,
                actor=self.owner,
                verb=ActivityVerb.CREATED,
                summary=f"entry {index}",
            )
        entries = list(self.overview_context()["recent_activity"])
        self.assertEqual(len(entries), 10)
        # The newest ten, not merely ten of them. Exact ordering is not asserted
        # because rows created inside one test can share a timestamp.
        summaries = {entry.summary for entry in entries}
        self.assertNotIn("entry 0", summaries)
        self.assertNotIn("entry 1", summaries)
        self.assertIn("entry 11", summaries)


class TaskReportTests(AdminOpsFixture):
    def report(self, params: dict | None = None):
        self.login_staff()
        response = self.client.get(reverse("admin_ops:task_report"), params or {})
        self.assertEqual(response.status_code, 200)
        return response

    def workload(self, response) -> dict:
        return {row["assignee__email"]: row for row in response.context["page_obj"]}

    def test_default_scope_covers_every_organization(self):
        response = self.report()
        breakdown = {
            row["value"]: row["total"] for row in response.context["status_breakdown"]
        }
        self.assertEqual(sum(breakdown.values()), 8)

        rows = self.workload(response)
        self.assertEqual(rows["member@example.com"]["total"], 4)
        self.assertEqual(rows["member@example.com"]["open"], 4)
        self.assertEqual(rows["owner@example.com"]["total"], 1)  # the done task
        self.assertEqual(rows["owner@example.com"]["open"], 0)
        self.assertEqual(rows["other@example.com"]["total"], 2)
        self.assertEqual(rows[None]["total"], 1)  # the unassigned backlog task

    def test_organization_filter_isolates_a_tenant(self):
        response = self.report({"organization": self.other_organization.pk})
        breakdown = {
            row["value"]: row["total"] for row in response.context["status_breakdown"]
        }
        self.assertEqual(breakdown[TaskStatus.TODO], 1)
        self.assertEqual(breakdown[TaskStatus.DONE], 1)
        self.assertEqual(sum(breakdown.values()), 2)

        rows = self.workload(response)
        self.assertEqual(list(rows), ["other@example.com"])
        self.assertNotIn("member@example.com", rows)

    def test_status_filter_narrows_the_workload_table(self):
        response = self.report({"status": TaskStatus.DONE})
        rows = self.workload(response)
        self.assertNotIn("member@example.com", rows)
        self.assertEqual(rows["owner@example.com"]["total"], 1)
        self.assertEqual(rows["owner@example.com"]["open"], 0)
        self.assertEqual(rows["other@example.com"]["open"], 0)
        self.assertNotIn(None, rows)

    def test_overdue_column_ignores_closed_work(self):
        place_task(
            self.organization,
            self.project,
            self.owner,
            "closed-but-past-due",
            TaskStatus.DONE,
            assignee=self.member,
            due=TODAY - timedelta(days=30),
        )
        response = self.report({"organization": self.organization.pk})
        self.assertEqual(self.workload(response)["member@example.com"]["overdue"], 1)

    def test_invalid_filters_fall_back_to_the_unfiltered_scope(self):
        response = self.report({"organization": "not-an-id", "status": "nonsense"})
        self.assertFalse(response.context["form"].is_valid())
        breakdown = {
            row["value"]: row["total"] for row in response.context["status_breakdown"]
        }
        self.assertEqual(sum(breakdown.values()), 8)


class TicketReportTests(AdminOpsFixture):
    def report(self, params: dict | None = None):
        self.login_staff()
        response = self.client.get(reverse("admin_ops:ticket_report"), params or {})
        self.assertEqual(response.status_code, 200)
        return response

    def test_status_breakdown_counts_every_status(self):
        breakdown = {
            row["value"]: row["total"]
            for row in self.report().context["status_breakdown"]
        }
        self.assertEqual(breakdown[TicketStatus.OPEN], 2)
        self.assertEqual(breakdown[TicketStatus.WAITING_ON_REQUESTER], 1)
        self.assertEqual(breakdown[TicketStatus.RESOLVED], 1)
        self.assertEqual(breakdown[TicketStatus.CLOSED], 1)
        self.assertEqual(sum(breakdown.values()), 5)

    def test_backlog_per_organization_counts_only_unresolved_tickets(self):
        rows = {
            row["organization__name"]: row for row in self.report().context["page_obj"]
        }
        self.assertEqual(
            rows["Acme"]["open"], 1
        )  # the resolved and closed ones are out
        self.assertEqual(rows["Acme"]["unassigned"], 0)
        self.assertEqual(rows["Globex"]["open"], 2)
        self.assertEqual(rows["Globex"]["unassigned"], 1)
        self.assertIsNotNone(rows["Globex"]["oldest"])

    def test_organization_filter_returns_one_row(self):
        rows = list(
            self.report({"organization": self.organization.pk}).context["page_obj"]
        )
        self.assertEqual([row["organization__name"] for row in rows], ["Acme"])


class DeliveryReportTests(AdminOpsFixture):
    def report(self, params: dict | None = None):
        self.login_staff()
        response = self.client.get(reverse("admin_ops:delivery_report"), params or {})
        self.assertEqual(response.status_code, 200)
        return response

    def test_matrix_pivots_one_grouped_query(self):
        context = self.report().context
        rows = {row["label"]: row for row in context["matrix"]}
        self.assertEqual(rows["In-app"]["total"], 2)
        self.assertEqual(rows["In-app"]["cells"], [0, 2, 0, 0])
        self.assertEqual(rows["Web push"]["cells"], [0, 0, 1, 0])
        self.assertEqual(rows["Telegram"]["cells"], [1, 0, 0, 0])
        self.assertEqual(rows["WhatsApp"]["cells"], [0, 0, 0, 1])
        self.assertEqual(
            context["matrix_columns"], ["Pending", "Sent", "Failed", "Skipped"]
        )

    def test_channel_filter_narrows_the_list(self):
        deliveries = list(
            self.report({"channel": Channel.WEB_PUSH}).context["page_obj"]
        )
        self.assertEqual(len(deliveries), 1)
        self.assertEqual(deliveries[0].channel, Channel.WEB_PUSH)
        # The matrix stays complete: it is the overview of all channels.
        self.assertEqual(len(self.report().context["matrix"]), 4)

    def test_status_filter_narrows_the_list(self):
        deliveries = list(
            self.report({"status": DeliveryStatus.SENT}).context["page_obj"]
        )
        self.assertEqual(len(deliveries), 2)
        self.assertTrue(all(d.status == DeliveryStatus.SENT for d in deliveries))

    def test_recipient_is_available_without_an_extra_query_per_row(self):
        # `select_related` is what makes this possible; the query-count test
        # below is the actual guard, this documents the intent.
        delivery = next(iter(self.report().context["page_obj"]))
        self.assertEqual(delivery.notification.recipient.email, "member@example.com")


class EmptyDatabaseTests(TestCase):
    """No users, no organizations, no rows at all: every page must still render."""

    @classmethod
    def setUpTestData(cls):
        cls.staff = make_user("staff@example.com", is_staff=True)

    def test_every_page_renders_and_reports_zero(self):
        self.client.force_login(self.staff)
        for url in admin_urls():
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

        response = self.client.get(reverse("admin_ops:overview"))
        # The only account in the database is the staff user reading the page.
        self.assertEqual(response.context["user_totals"]["total"], 1)
        for key in (
            "organization_totals",
            "task_totals",
            "ticket_totals",
            "notification_totals",
            "delivery_totals",
        ):
            self.assertTrue(
                all(value == 0 for value in response.context[key].values()), key
            )
        # Status rows exist with zero totals rather than disappearing.
        self.assertEqual(len(response.context["task_breakdown"]), 7)
        self.assertEqual(
            {row["total"] for row in response.context["task_breakdown"]}, {0}
        )
        self.assertEqual(len(response.context["recent_activity"]), 0)

    def test_reports_render_their_empty_states(self):
        self.client.force_login(self.staff)
        for name in ("task_report", "ticket_report", "delivery_report"):
            with self.subTest(view=name):
                response = self.client.get(reverse(f"admin_ops:{name}"))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(list(response.context["page_obj"]), [])
                self.assertContains(response, "No ")


class PaginationTests(AdminOpsFixture):
    def test_delivery_list_is_paginated(self):
        for index in range(27):
            add_delivery(
                self.member,
                self.organization,
                Channel.WEB_PUSH,
                DeliveryStatus.FAILED,
                attempts=5,
                last_error=f"boom {index}",
            )
        self.login_staff()
        first = self.client.get(
            reverse("admin_ops:delivery_report"), {"status": "failed"}
        )
        self.assertEqual(len(first.context["page_obj"]), 25)
        self.assertEqual(first.context["page_obj"].paginator.num_pages, 2)

        second = self.client.get(
            reverse("admin_ops:delivery_report"), {"status": "failed", "page": "2"}
        )
        # 27 new + 1 fixture failure
        self.assertEqual(len(second.context["page_obj"]), 3)

        beyond = self.client.get(
            reverse("admin_ops:delivery_report"), {"status": "failed", "page": "99"}
        )
        self.assertEqual(beyond.status_code, 200)
        self.assertEqual(beyond.context["page_obj"].number, 2)

    def test_ticket_report_paginates_organizations(self):
        owner = make_user("bulk@example.com")
        for index in range(26):
            organization = make_org(f"Bulk {index}", owner)
            make_ticket(organization, owner, subject=f"Bulk ticket {index}")

        self.login_staff()
        first = self.client.get(reverse("admin_ops:ticket_report"))
        self.assertEqual(len(first.context["page_obj"]), 25)
        self.assertEqual(first.context["page_obj"].paginator.num_pages, 2)

        second = self.client.get(reverse("admin_ops:ticket_report"), {"page": "2"})
        self.assertEqual(len(second.context["page_obj"]), 3)  # Acme, Globex + 1 bulk


class ReadOnlyAdministrationTests(AdminOpsFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.activity = record_activity(
            organization=cls.organization,
            actor=cls.owner,
            verb=ActivityVerb.CREATED,
            summary="Something happened",
        )

    def test_activity_admin_refuses_add_change_and_delete(self):
        self.client.force_login(self.superuser)
        base = "/admin/activity/activity/"

        self.assertEqual(self.client.get(base).status_code, 200)
        self.assertEqual(self.client.get(f"{base}add/").status_code, 403)
        # Django serves the change page read-only when only view permission is
        # available; the write itself must be refused.
        self.assertEqual(
            self.client.get(f"{base}{self.activity.pk}/change/").status_code, 200
        )
        self.assertEqual(
            self.client.post(
                f"{base}{self.activity.pk}/change/",
                {"verb": ActivityVerb.CLOSED, "summary": "edited"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(f"{base}{self.activity.pk}/delete/", {}).status_code, 403
        )
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.summary, "Something happened")
        self.assertTrue(Activity.objects.filter(pk=self.activity.pk).exists())

    def test_activity_admin_permission_methods(self):
        model_admin = django_admin.site._registry[Activity]
        request = self.client.request().wsgi_request
        request.user = self.superuser
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))


# Measured against PostgreSQL; see the query-count section of the Phase 16 report.
EXPECTED_QUERIES = {
    "admin_ops:overview": 14,
    "admin_ops:task_report": 8,
    "admin_ops:ticket_report": 8,
    "admin_ops:delivery_report": 7,
    "admin_ops:help_index": 4,
}


class QueryCountTests(AdminOpsFixture):
    def assert_counts(self) -> None:
        self.login_staff()
        for name, expected in EXPECTED_QUERIES.items():
            with self.subTest(view=name):
                with self.assertNumQueries(expected):
                    response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)

    def test_small_data_set(self):
        self.assert_counts()

    def test_large_data_set_costs_the_same(self):
        # 40 extra tasks, 30 extra tickets, 60 extra deliveries, 12 extra
        # assignees. If any view loaded rows one at a time, the count would move.
        for index in range(12):
            person = make_user(f"worker-{index}@example.com")
            add_member(self.organization, person)
            for j in range(3):
                place_task(
                    self.organization,
                    self.project,
                    self.owner,
                    f"bulk-task-{index}-{j}",
                    TaskStatus.TODO,
                    assignee=person,
                    due=TODAY + timedelta(days=j),
                )
        for index in range(30):
            place_ticket(
                self.other_organization,
                self.other_owner,
                f"bulk-{index}",
                TicketStatus.OPEN,
            )
        for index in range(60):
            add_delivery(
                self.member,
                self.organization,
                Channel.TELEGRAM,
                DeliveryStatus.FAILED,
                attempts=5,
                last_error=f"bulk {index}",
            )

        self.assert_counts()

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.notifications.models import EventType, Notification
from apps.organizations.middleware import SESSION_KEY
from apps.organizations.models import Membership
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.services import (
    assign_ticket,
    change_ticket_status,
    create_ticket,
)
from apps.tickets.transitions import allowed_targets, can_transition

from .factories import add_member, make_org, make_ticket, make_user


class TicketNumberingTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)

    def test_numbers_start_at_one_and_increment(self):
        first = make_ticket(self.organization, self.owner, subject="First")
        second = make_ticket(self.organization, self.owner, subject="Second")
        self.assertEqual(first.number, 1)
        self.assertEqual(second.number, 2)

    def test_numbering_is_per_organization(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)

        mine = make_ticket(self.organization, self.owner, subject="Mine")
        theirs = make_ticket(other_org, other_owner, subject="Theirs")
        mine_second = make_ticket(self.organization, self.owner, subject="Mine again")

        self.assertEqual(mine.number, 1)
        self.assertEqual(theirs.number, 1)
        self.assertEqual(mine_second.number, 2)


class TicketLifecycleTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.ticket = make_ticket(self.organization, self.owner)

    def test_resolving_sets_resolved_at(self):
        ticket = change_ticket_status(
            ticket=self.ticket, new_status=TicketStatus.RESOLVED, actor=self.owner
        )
        self.assertIsNotNone(ticket.resolved_at)
        self.assertIsNone(ticket.closed_at)

    def test_closing_sets_closed_at(self):
        change_ticket_status(
            ticket=self.ticket, new_status=TicketStatus.RESOLVED, actor=self.owner
        )
        ticket = change_ticket_status(
            ticket=self.ticket, new_status=TicketStatus.CLOSED, actor=self.owner
        )
        self.assertIsNotNone(ticket.closed_at)

    def test_reopening_clears_timestamps(self):
        change_ticket_status(
            ticket=self.ticket, new_status=TicketStatus.CLOSED, actor=self.owner
        )
        ticket = change_ticket_status(
            ticket=self.ticket, new_status=TicketStatus.OPEN, actor=self.owner
        )
        self.assertIsNone(ticket.resolved_at)
        self.assertIsNone(ticket.closed_at)

    def test_waiting_cannot_close_directly(self):
        change_ticket_status(
            ticket=self.ticket,
            new_status=TicketStatus.WAITING_ON_REQUESTER,
            actor=self.owner,
        )
        with self.assertRaises(ValidationError):
            change_ticket_status(
                ticket=self.ticket, new_status=TicketStatus.CLOSED, actor=self.owner
            )

    def test_closed_can_only_reopen(self):
        targets = [value for value, _label in allowed_targets(TicketStatus.CLOSED)]
        self.assertEqual(targets, [TicketStatus.OPEN])
        self.assertFalse(can_transition(TicketStatus.CLOSED, TicketStatus.RESOLVED))

    def test_assignee_must_be_member(self):
        outsider = make_user("outsider@example.com")
        with self.assertRaises(ValidationError):
            create_ticket(
                organization=self.organization,
                requester=self.owner,
                subject="Bad assignee",
                assignee=outsider,
            )


class TicketIsolationTests(TestCase):
    def setUp(self):
        self.alice = make_user("alice@example.com")
        self.bob = make_user("bob@example.com")
        self.org_a = make_org("Alpha", self.alice)
        self.org_b = make_org("Beta", self.bob)
        self.ticket_a = make_ticket(self.org_a, self.alice, subject="Alpha secret")

    def test_foreign_ticket_is_not_reachable(self):
        self.client.force_login(self.bob)
        session = self.client.session
        session[SESSION_KEY] = str(self.org_b.pk)
        session.save()

        response = self.client.get(
            reverse("tickets:detail", kwargs={"pk": self.ticket_a.pk})
        )
        self.assertEqual(response.status_code, 404)

    def test_foreign_ticket_not_in_list(self):
        self.client.force_login(self.bob)
        session = self.client.session
        session[SESSION_KEY] = str(self.org_b.pk)
        session.save()

        response = self.client.get(reverse("tickets:list"))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.ticket_a, response.context["tickets"])

    def test_ticket_creates_activity_entry(self):
        self.assertTrue(self.ticket_a.activities.filter(verb="created").exists())


class TicketViewTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)

    def test_create_ticket_through_view(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("tickets:create"),
            {
                "subject": "VPN is down",
                "description": "Cannot connect",
                "priority": "high",
                "category": "",
                "assignee": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        ticket = Ticket.objects.get(subject="VPN is down")
        self.assertEqual(ticket.requester, self.owner)
        self.assertEqual(ticket.status, TicketStatus.OPEN)

    def test_empty_subject_is_rejected(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("tickets:create"),
            {
                "subject": "",
                "description": "",
                "priority": "low",
                "category": "",
                "assignee": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Ticket.objects.exists())


class TicketAssignmentTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.assignee = make_user("assignee@example.com")
        add_member(self.organization, self.assignee)
        self.other = make_user("other@example.com")
        add_member(self.organization, self.other)
        self.ticket = make_ticket(self.organization, self.owner)

    def assigned_activity(self):
        return self.ticket.activities.filter(verb="assigned")

    def assigned_notifications(self, recipient):
        return Notification.objects.filter(
            recipient=recipient, event_type=EventType.TICKET_ASSIGNED
        )

    def test_initial_assignment_records_activity_and_notifies_the_assignee(self):
        assign_ticket(ticket=self.ticket, assignee=self.assignee, actor=self.owner)

        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assignee, self.assignee)
        self.assertEqual(self.assigned_activity().count(), 1)
        self.assertEqual(self.assigned_notifications(self.assignee).count(), 1)
        self.assertFalse(self.assigned_notifications(self.owner).exists())

    def test_reassignment_notifies_only_the_new_assignee(self):
        assign_ticket(ticket=self.ticket, assignee=self.assignee, actor=self.owner)
        assign_ticket(ticket=self.ticket, assignee=self.other, actor=self.owner)

        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assignee, self.other)
        self.assertEqual(self.assigned_activity().count(), 2)
        self.assertEqual(self.assigned_notifications(self.assignee).count(), 1)
        self.assertEqual(self.assigned_notifications(self.other).count(), 1)

    def test_repeated_assignment_to_the_same_member_is_a_no_op(self):
        assign_ticket(ticket=self.ticket, assignee=self.assignee, actor=self.owner)
        assign_ticket(ticket=self.ticket, assignee=self.assignee, actor=self.owner)

        self.assertEqual(self.assigned_activity().count(), 1)
        self.assertEqual(self.assigned_notifications(self.assignee).count(), 1)

    def test_self_assignment_records_activity_but_does_not_notify(self):
        assign_ticket(ticket=self.ticket, assignee=self.owner, actor=self.owner)

        self.assertEqual(self.assigned_activity().count(), 1)
        self.assertFalse(
            Notification.objects.filter(event_type=EventType.TICKET_ASSIGNED).exists()
        )

    def test_unassignment_records_activity_without_a_notification(self):
        assign_ticket(ticket=self.ticket, assignee=self.assignee, actor=self.owner)
        assign_ticket(ticket=self.ticket, assignee=None, actor=self.owner)

        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.assignee)
        self.assertEqual(self.assigned_activity().count(), 2)
        self.assertEqual(
            Notification.objects.filter(event_type=EventType.TICKET_ASSIGNED).count(), 1
        )

    def test_assignment_to_a_non_member_is_rejected(self):
        outsider = make_user("outsider@example.com")

        with self.assertRaises(ValidationError):
            assign_ticket(ticket=self.ticket, assignee=outsider, actor=self.owner)

        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.assignee)
        self.assertFalse(self.assigned_activity().exists())
        self.assertFalse(
            Notification.objects.filter(event_type=EventType.TICKET_ASSIGNED).exists()
        )

    def test_assignment_to_an_inactive_membership_is_rejected(self):
        membership = Membership.objects.get(
            organization=self.organization, user=self.assignee
        )
        membership.is_active = False
        membership.save(update_fields=["is_active"])

        with self.assertRaises(ValidationError):
            assign_ticket(ticket=self.ticket, assignee=self.assignee, actor=self.owner)

        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.assignee)
        self.assertFalse(self.assigned_activity().exists())

    def test_view_assignment_records_activity_and_notification(self):
        self.login_user(self.owner)

        response = self.client.post(
            reverse("tickets:assign", kwargs={"pk": self.ticket.pk}),
            {"assignee": str(self.assignee.pk)},
        )

        self.assertEqual(response.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assignee, self.assignee)
        self.assertEqual(self.assigned_activity().count(), 1)
        self.assertEqual(self.assigned_notifications(self.assignee).count(), 1)

    def test_view_assignment_rejects_a_non_member(self):
        outsider = make_user("outsider@example.com")
        self.login_user(self.owner)

        response = self.client.post(
            reverse("tickets:assign", kwargs={"pk": self.ticket.pk}),
            {"assignee": str(outsider.pk)},
        )

        self.assertEqual(response.status_code, 404)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.assignee)
        self.assertFalse(self.assigned_activity().exists())

    def login_user(self, user):
        self.client.force_login(user)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def test_foreign_ticket_cannot_be_assigned(self):
        other_owner = make_user("foreign-owner@example.com")
        other_org = make_org("Foreign", other_owner)
        foreign_ticket = make_ticket(other_org, other_owner)
        self.login_user(self.owner)

        response = self.client.post(
            reverse("tickets:assign", kwargs={"pk": foreign_ticket.pk}),
            {"assignee": str(self.assignee.pk)},
        )

        self.assertEqual(response.status_code, 404)
        foreign_ticket.refresh_from_db()
        self.assertIsNone(foreign_ticket.assignee)


class TicketEditWorkflowTests(TestCase):
    """Ticket edits must use the services and record material changes once."""

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.assignee = make_user("assignee@example.com")
        add_member(self.organization, self.assignee)
        self.ticket = make_ticket(self.organization, self.owner, subject="Original")

        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def payload(self, **overrides):
        data = {
            "subject": self.ticket.subject,
            "description": self.ticket.description,
            "category": "",
            "priority": self.ticket.priority,
            "assignee": "",
        }
        data.update(overrides)
        return data

    def edit_url(self):
        return reverse("tickets:update", kwargs={"pk": self.ticket.pk})

    def assigned_activity(self):
        return self.ticket.activities.filter(verb="assigned")

    def assigned_notifications(self, recipient):
        return Notification.objects.filter(
            recipient=recipient, event_type=EventType.TICKET_ASSIGNED
        )

    def test_form_assignment_records_activity_and_notification_once(self):
        response = self.client.post(
            self.edit_url(),
            self.payload(assignee=str(self.assignee.pk), subject="Renamed"),
        )

        self.assertEqual(response.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assignee, self.assignee)
        self.assertEqual(self.ticket.subject, "Renamed")
        self.assertEqual(self.assigned_activity().count(), 1)
        self.assertEqual(self.assigned_notifications(self.assignee).count(), 1)
        self.assertEqual(self.ticket.activities.filter(verb="updated").count(), 1)

    def test_editing_with_the_same_assignee_does_not_duplicate_events(self):
        self.client.post(self.edit_url(), self.payload(assignee=str(self.assignee.pk)))
        self.client.post(
            self.edit_url(),
            self.payload(assignee=str(self.assignee.pk), subject="Second"),
        )

        self.assertEqual(self.assigned_activity().count(), 1)
        self.assertEqual(self.assigned_notifications(self.assignee).count(), 1)

    def test_unrelated_edit_records_an_updated_event_only(self):
        self.client.post(self.edit_url(), self.payload(subject="Clarified"))

        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.subject, "Clarified")
        self.assertEqual(self.ticket.activities.filter(verb="updated").count(), 1)
        self.assertFalse(self.assigned_activity().exists())
        self.assertFalse(
            Notification.objects.filter(event_type=EventType.TICKET_ASSIGNED).exists()
        )

    def test_unchanged_edit_records_nothing(self):
        self.client.post(self.edit_url(), self.payload())

        self.assertFalse(self.ticket.activities.filter(verb="updated").exists())

    def test_foreign_assignee_is_rejected_without_partial_edits(self):
        outsider = make_user("outsider@example.com")

        response = self.client.post(
            self.edit_url(),
            self.payload(assignee=str(outsider.pk), subject="Should not stick"),
        )

        self.assertEqual(response.status_code, 200)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.assignee)
        self.assertEqual(self.ticket.subject, "Original")
        self.assertFalse(self.assigned_activity().exists())


class TicketPaginationTests(TestCase):
    """Pagination links must carry the filters that produced the page."""

    PAGE_SIZE = 25

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        for index in range(60):
            create_ticket(
                organization=self.organization,
                requester=self.owner,
                subject=f"High {index:02d}",
                priority="high",
            )
        for index in range(5):
            create_ticket(
                organization=self.organization,
                requester=self.owner,
                subject=f"Low {index:02d}",
                priority="low",
            )
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def list_url(self, query):
        return f"{reverse('tickets:list')}?{query}"

    def test_pagination_without_filters(self):
        response = self.client.get(self.list_url("page=2"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["pagination_query"], "")
        self.assertContains(response, 'href="?page=1"')
        self.assertContains(response, 'href="?page=3"')

    def test_single_filter_is_preserved_on_both_links(self):
        response = self.client.get(self.list_url("priority=high&page=2"))

        self.assertEqual(response.context["pagination_query"], "priority=high")
        self.assertContains(response, 'href="?priority=high&amp;page=1"')
        self.assertContains(response, 'href="?priority=high&amp;page=3"')

    def test_multiple_filters_are_preserved(self):
        response = self.client.get(self.list_url("status=open&priority=high&page=2"))

        self.assertEqual(
            response.context["pagination_query"], "status=open&priority=high"
        )
        self.assertContains(
            response, 'href="?status=open&amp;priority=high&amp;page=1"'
        )

    def test_search_is_preserved_with_filters(self):
        response = self.client.get(self.list_url("q=High&status=open&page=2"))

        self.assertEqual(response.context["pagination_query"], "q=High&status=open")
        self.assertContains(response, 'href="?q=High&amp;status=open&amp;page=3"')

    def test_backward_navigation_keeps_filters(self):
        response = self.client.get(self.list_url("priority=high&page=3"))

        self.assertContains(response, 'href="?priority=high&amp;page=2"')
        self.assertFalse(response.context["page_obj"].has_next())

    def test_invalid_page_value_falls_back_to_the_first_page(self):
        response = self.client.get(self.list_url("priority=high&page=abc"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].number, 1)
        self.assertEqual(response.context["pagination_query"], "priority=high")

    def test_out_of_range_page_value_lands_on_the_last_page(self):
        response = self.client.get(self.list_url("priority=high&page=999"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["page_obj"].number,
            response.context["page_obj"].paginator.num_pages,
        )

    def test_paginated_results_stay_inside_the_active_organization(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        for index in range(30):
            create_ticket(
                organization=other_org,
                requester=other_owner,
                subject=f"Theirs {index:02d}",
            )

        response = self.client.get(self.list_url("page=2"))

        titles = [ticket.subject for ticket in response.context["tickets"]]
        self.assertTrue(all(not title.startswith("Theirs") for title in titles))

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.organizations.middleware import SESSION_KEY
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.services import change_ticket_status, create_ticket
from apps.tickets.transitions import allowed_targets, can_transition

from .factories import make_org, make_ticket, make_user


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

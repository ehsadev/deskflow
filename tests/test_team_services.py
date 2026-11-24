"""Phase 6 — team removal revokes, it does not delete (design §5.3, §8.4)."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.tasks.models import TaskStatus
from apps.teams.models import TeamMembership
from apps.teams.services import remove_team_member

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


class RemoveTeamMemberTests(TestCase):
    def setUp(self):
        self.owner = make_user("team-service-owner@example.com")
        self.member = make_user("team-service-member@example.com")
        self.organization = make_org("Team service", self.owner)
        add_member(self.organization, self.member)
        self.team = make_team(
            self.organization, name="Service team", creator=self.owner
        )
        self.membership = add_team_member(self.team, self.member)
        self.project = make_project(
            self.organization, self.owner, name="Service project"
        )
        connect_team(self.project, self.team)

    def test_removal_deactivates_the_row_and_keeps_it(self):
        removed = remove_team_member(membership=self.membership, actor=self.owner)
        self.assertFalse(removed.is_active)
        self.assertTrue(TeamMembership.objects.filter(pk=self.membership.pk).exists())

    def test_open_work_blocks_removal(self):
        task = make_task(self.organization, self.project, self.owner)
        task.assignee = self.member
        task.team = self.team
        task.save(update_fields=["assignee", "team"])
        with self.assertRaises(ValidationError) as caught:
            remove_team_member(membership=self.membership, actor=self.owner)
        self.assertEqual(caught.exception.code, "open_tasks")
        self.membership.refresh_from_db()
        self.assertTrue(self.membership.is_active)

    def test_finished_work_does_not_block_removal(self):
        task = make_task(self.organization, self.project, self.owner)
        task.assignee = self.member
        task.team = self.team
        task.status = TaskStatus.DONE
        task.save(update_fields=["assignee", "team", "status"])
        removed = remove_team_member(membership=self.membership, actor=self.owner)
        self.assertFalse(removed.is_active)

    def test_removal_is_idempotent(self):
        remove_team_member(membership=self.membership, actor=self.owner)
        self.membership.refresh_from_db()
        again = remove_team_member(membership=self.membership, actor=self.owner)
        self.assertFalse(again.is_active)

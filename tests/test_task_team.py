"""Phase 4 acceptance tests: ProjectTeam and the responsible team.

Covers migration plan §6.6 and the Phase 4 test matrix: the join's domain
rules, the task/team integrity rules on every write path (service, HTML form,
DRF, admin/direct model), assignee eligibility, tenant isolation, the
reconciliation report, and the backfill's forward/reverse behaviour.

Migration classes use historical models only, exactly like the migrations
themselves.
"""

from __future__ import annotations

import logging
import threading
from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.models import ProtectedError
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from apps.access.models import Role as AccessRole
from apps.activity.models import Activity, ActivityVerb
from apps.organizations.middleware import SESSION_KEY
from apps.organizations.models import Membership, Organization
from apps.organizations.services import remove_member
from apps.projects.models import Project, ProjectTeam
from apps.projects.services import connect_team_to_project, disconnect_team_from_project
from apps.tasks import services as task_services
from apps.tasks.admin import TaskAdminForm
from apps.tasks.forms import TaskForm
from apps.tasks.management.commands.report_task_teams import Command as ReportCommand
from apps.tasks.models import Task, TaskStatus
from apps.tasks.services import (
    assign_task,
    change_task_status,
    create_task,
    set_task_team,
    update_task,
)
from apps.teams.models import Team, TeamMembership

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


def error_codes(exception: ValidationError) -> set[str]:
    """The reason codes on a field-keyed ``ValidationError``.

    ``ValidationError.code`` is only populated for a flat message; a ``dict``
    error keeps its codes on ``error_list``.
    """
    codes: set[str] = set()
    if hasattr(exception, "error_dict"):
        for errors in exception.error_dict.values():
            codes.update(error.code for error in errors)
    else:
        codes.update(error.code for error in exception.error_list)
    return codes


LOGGER_NAME = "deskflow.migrations.tasks"
BACKFILL_MODULE = "apps.tasks.migrations.0003_backfill_task_team"
SCHEMA_STATE = ("tasks", "0002_team")
BACKFILL_STATE = ("tasks", "0003_backfill_task_team")


# --- ProjectTeam -------------------------------------------------------------


class ProjectTeamServiceTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)

    def test_connect_creates_one_link(self):
        link, created = connect_team_to_project(project=self.project, team=self.team)

        self.assertTrue(created)
        self.assertEqual(link.project, self.project)
        self.assertEqual(link.team, self.team)
        self.assertEqual(self.project.team_links.count(), 1)

    def test_connecting_twice_returns_the_existing_link(self):
        first, created = connect_team_to_project(project=self.project, team=self.team)
        second, created_again = connect_team_to_project(
            project=self.project, team=self.team
        )

        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(ProjectTeam.objects.count(), 1)

    def test_cross_organization_connection_is_refused(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign = make_team(other_org, name="Foreign", creator=other_owner)

        with self.assertRaises(ValidationError) as caught:
            connect_team_to_project(project=self.project, team=foreign)

        self.assertIn("team_wrong_organization", error_codes(caught.exception))
        self.assertFalse(ProjectTeam.objects.exists())

    def test_a_project_can_connect_several_teams(self):
        support = make_team(self.organization, name="Support", creator=self.owner)

        connect_team_to_project(project=self.project, team=self.team)
        connect_team_to_project(project=self.project, team=support)

        self.assertEqual(self.project.team_links.count(), 2)

    def test_saving_a_project_with_its_legacy_team_mirrors_the_link(self):
        """A legacy-column write must leave a link a task can point at."""
        other = make_project(self.organization, self.owner, name="Borealis")
        other.team = self.team
        other.save()

        self.assertTrue(
            ProjectTeam.objects.filter(project=other, team=self.team).exists()
        )

    def test_a_cross_organization_legacy_value_is_not_mirrored(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign = make_team(other_org, name="Foreign", creator=other_owner)
        other = make_project(self.organization, self.owner, name="Borealis")

        Project.objects.filter(pk=other.pk).update(
            team=foreign, updated_at=other.updated_at
        )
        Project.objects.get(pk=other.pk).save()

        self.assertFalse(ProjectTeam.objects.filter(project=other).exists())

    def test_disconnect_removes_the_link_and_clears_the_legacy_value(self):
        connect_team_to_project(project=self.project, team=self.team)
        self.project.team = self.team
        self.project.save()

        self.assertTrue(
            disconnect_team_from_project(project=self.project, team=self.team)
        )

        self.assertFalse(self.project.team_links.exists())
        self.project.refresh_from_db()
        self.assertIsNone(self.project.team_id)

    def test_disconnect_refuses_while_tasks_reference_the_team(self):
        connect_team_to_project(project=self.project, team=self.team)
        make_task(self.organization, self.project, self.owner, team=self.team)

        with self.assertRaises(ValidationError) as caught:
            disconnect_team_from_project(project=self.project, team=self.team)

        self.assertIn("team_has_tasks", error_codes(caught.exception))
        self.assertTrue(self.project.team_links.exists())

    def test_disconnecting_an_absent_link_is_a_no_op(self):
        self.assertFalse(
            disconnect_team_from_project(project=self.project, team=self.team)
        )

    def test_managing_the_join_is_organization_admin_only(self):
        """The only Phase 4 surface is the admin-gated project form."""
        member = make_user("member@example.com")
        add_member(self.organization, member)
        self.client.force_login(member)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

        response = self.client.post(
            reverse("projects:update", kwargs={"pk": self.project.pk}),
            {
                "name": self.project.name,
                "description": "",
                "status": self.project.status,
                "team": str(self.team.pk),
                "start_date": "",
                "due_date": "",
            },
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(ProjectTeam.objects.exists())


# --- Task creation -----------------------------------------------------------


class TaskTeamCreationTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)

    def create(self, **overrides):
        values = {
            "organization": self.organization,
            "project": self.project,
            "team": self.team,
            "title": "Task",
            "actor": self.owner,
        }
        values.update(overrides)
        return create_task(**values)

    def test_create_with_a_connected_team(self):
        task = self.create()

        self.assertEqual(task.team, self.team)
        self.assertTrue(
            Activity.objects.filter(task=task, verb=ActivityVerb.CREATED).exists()
        )

    def test_create_without_a_team_is_refused(self):
        with self.assertRaises(ValidationError) as caught:
            self.create(team=None)

        self.assertIn("team_required", error_codes(caught.exception))
        self.assertFalse(Task.objects.exists())

    def test_create_with_a_team_from_another_project_is_refused(self):
        other_project = make_project(self.organization, self.owner, name="Other")
        other_team = make_team(self.organization, name="Other team", creator=self.owner)
        connect_team(other_project, other_team)

        with self.assertRaises(ValidationError) as caught:
            self.create(team=other_team)

        self.assertIn("team", caught.exception.message_dict)
        self.assertFalse(Task.objects.exists())

    def test_create_with_a_team_from_another_organization_is_refused(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign_team = make_team(other_org, name="Foreign", creator=other_owner)

        with self.assertRaises(ValidationError):
            self.create(team=foreign_team)

        self.assertFalse(Task.objects.exists())

    def test_create_with_an_assignee_outside_the_team_is_refused(self):
        member = make_user("member@example.com")
        add_member(self.organization, member)

        with self.assertRaises(ValidationError) as caught:
            self.create(assignee=member)

        self.assertIn("assignee", caught.exception.message_dict)
        self.assertFalse(Task.objects.exists())

    def test_create_with_an_active_team_member_as_assignee(self):
        member = make_user("member@example.com")
        add_member(self.organization, member)
        add_team_member(self.team, member)

        task = self.create(assignee=member)

        self.assertEqual(task.assignee, member)

    def test_create_in_a_project_with_two_teams_is_explicit(self):
        support = make_team(self.organization, name="Support", creator=self.owner)
        connect_team(self.project, support)

        task = self.create(team=support)

        self.assertEqual(task.team, support)

    def test_create_after_a_team_is_disconnected_is_refused(self):
        disconnect_team_from_project(project=self.project, team=self.team)

        with self.assertRaises(ValidationError) as caught:
            self.create()

        self.assertIn("team", caught.exception.message_dict)
        self.assertFalse(Task.objects.exists())

    def test_direct_model_creation_without_a_team_is_refused(self):
        task = Task(
            organization=self.organization,
            project=self.project,
            title="Direct",
        )

        with self.assertRaises(ValidationError) as caught:
            task.full_clean()

        self.assertIn("team", caught.exception.message_dict)

    def test_direct_model_creation_with_a_foreign_team_is_refused(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign_team = make_team(other_org, name="Foreign", creator=other_owner)
        task = Task(
            organization=self.organization,
            project=self.project,
            team=foreign_team,
            title="Direct",
        )

        with self.assertRaises(ValidationError) as caught:
            task.full_clean()

        self.assertIn("team", caught.exception.message_dict)


# --- Changing the responsible team ------------------------------------------


class SetTaskTeamTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)
        self.support = make_team(self.organization, name="Support", creator=self.owner)
        connect_team(self.project, self.support)

        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)
        add_team_member(self.team, self.member)

        self.task = make_task(
            self.organization, self.project, self.owner, team=self.team
        )

    def test_change_records_old_and_new_team(self):
        updated = set_task_team(task=self.task, team=self.support, actor=self.owner)

        self.assertEqual(updated.team, self.support)
        activity = Activity.objects.get(task=self.task, verb=ActivityVerb.TEAM_ASSIGNED)
        self.assertEqual(activity.metadata["from_team_id"], str(self.team.pk))
        self.assertEqual(activity.metadata["to_team_id"], str(self.support.pk))
        self.assertFalse(activity.metadata["assignee_cleared"])

    def test_resubmitting_the_same_team_is_not_an_event(self):
        set_task_team(task=self.task, team=self.team, actor=self.owner)

        self.assertFalse(
            Activity.objects.filter(verb=ActivityVerb.TEAM_ASSIGNED).exists()
        )

    def test_team_not_connected_to_the_project_is_refused(self):
        detached = make_team(self.organization, name="Detached", creator=self.owner)

        with self.assertRaises(ValidationError) as caught:
            set_task_team(task=self.task, team=detached, actor=self.owner)

        self.assertIn("team", caught.exception.message_dict)
        self.task.refresh_from_db()
        self.assertEqual(self.task.team, self.team)

    def test_team_from_another_organization_is_refused(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign = make_team(other_org, name="Foreign", creator=other_owner)

        with self.assertRaises(ValidationError):
            set_task_team(task=self.task, team=foreign, actor=self.owner)

        self.task.refresh_from_db()
        self.assertEqual(self.task.team, self.team)

    def test_unsetting_the_team_is_refused(self):
        with self.assertRaises(ValidationError) as caught:
            set_task_team(task=self.task, team=None, actor=self.owner)

        self.assertIn("team_required", error_codes(caught.exception))

    def test_ineligible_assignee_requires_the_explicit_clear_flag(self):
        assign_task(task=self.task, assignee=self.member, actor=self.owner)

        with self.assertRaises(ValidationError) as caught:
            set_task_team(task=self.task, team=self.support, actor=self.owner)

        self.assertIn("assignee_not_in_team", error_codes(caught.exception))
        self.task.refresh_from_db()
        self.assertEqual(self.task.team, self.team)
        self.assertEqual(self.task.assignee, self.member)

    def test_explicit_clear_drops_the_ineligible_assignee(self):
        assign_task(task=self.task, assignee=self.member, actor=self.owner)

        updated = set_task_team(
            task=self.task,
            team=self.support,
            actor=self.owner,
            clear_assignee=True,
        )

        self.assertIsNone(updated.assignee)
        activity = Activity.objects.get(task=self.task, verb=ActivityVerb.TEAM_ASSIGNED)
        self.assertTrue(activity.metadata["assignee_cleared"])

    def test_a_team_change_keeps_an_eligible_assignee(self):
        add_team_member(self.support, self.member)
        assign_task(task=self.task, assignee=self.member, actor=self.owner)

        updated = set_task_team(task=self.task, team=self.support, actor=self.owner)

        self.assertEqual(updated.assignee, self.member)

    def test_team_assignment_activity_can_be_written(self):
        """The new verb must pass the database CHECK constraint."""
        set_task_team(task=self.task, team=self.support, actor=self.owner)

        self.assertEqual(
            Activity.objects.filter(
                task=self.task, verb=ActivityVerb.TEAM_ASSIGNED
            ).count(),
            1,
        )


class TaskUpdateIntegrityTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)
        self.replacement = make_team(
            self.organization, name="Support", creator=self.owner
        )
        connect_team(self.project, self.replacement)
        self.task = make_task(
            self.organization, self.project, self.owner, team=self.team
        )

    def test_updating_the_team_through_update_task(self):
        updated = update_task(
            task=self.task,
            actor=self.owner,
            changes={"team": self.replacement, "title": "Renamed"},
        )

        self.assertEqual(updated.team, self.replacement)
        self.assertEqual(updated.title, "Renamed")
        self.assertEqual(
            Activity.objects.filter(
                task=self.task, verb=ActivityVerb.TEAM_ASSIGNED
            ).count(),
            1,
        )

    def test_an_explicit_null_project_is_refused(self):
        with self.assertRaises(ValidationError) as caught:
            update_task(task=self.task, actor=self.owner, changes={"project": None})

        self.assertIn("project", caught.exception.message_dict)
        self.task.refresh_from_db()
        self.assertEqual(self.task.project, self.project)

    def test_moving_to_a_project_the_team_is_not_connected_to_is_refused(self):
        other_project = make_project(self.organization, self.owner, name="Other")

        with self.assertRaises(ValidationError) as caught:
            update_task(
                task=self.task,
                actor=self.owner,
                changes={"project": other_project, "title": "Should not stick"},
            )

        self.assertIn("team", caught.exception.message_dict)
        self.task.refresh_from_db()
        self.assertEqual(self.task.project, self.project)
        self.assertEqual(self.task.title, "Fix the thing")

    def test_moving_to_a_project_with_a_valid_team_is_allowed(self):
        other_project = make_project(self.organization, self.owner, name="Other")
        other_team = make_team(self.organization, name="Other team", creator=self.owner)
        connect_team(other_project, other_team)

        updated = update_task(
            task=self.task,
            actor=self.owner,
            changes={"project": other_project, "team": other_team},
        )

        self.assertEqual(updated.project, other_project)
        self.assertEqual(updated.team, other_team)

    def test_a_teamless_legacy_row_stays_editable(self):
        legacy = make_task(self.organization, self.project, self.owner, team=self.team)
        Task.objects.filter(pk=legacy.pk).update(team=None)

        updated = update_task(
            task=legacy, actor=self.owner, changes={"title": "Reconciled later"}
        )

        self.assertEqual(updated.title, "Reconciled later")
        self.assertIsNone(updated.team_id)

    def test_a_project_move_through_the_form_is_rejected(self):
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()
        other_project = make_project(self.organization, self.owner, name="Other")

        response = self.client.post(
            reverse("tasks:update", kwargs={"pk": self.task.pk}),
            {
                "title": "Should not stick",
                "description": "",
                "project": str(other_project.pk),
                "team": str(self.team.pk),
                "priority": "medium",
                "assignee": "",
                "due_date": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.task.refresh_from_db()
        self.assertEqual(self.task.project, self.project)


# --- Assignee eligibility ---------------------------------------------------


class AssigneeEligibilityTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)
        self.task = make_task(
            self.organization, self.project, self.owner, team=self.team
        )
        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)

    def test_assignee_outside_the_team_is_refused(self):
        with self.assertRaises(ValidationError) as caught:
            assign_task(task=self.task, assignee=self.member, actor=self.owner)

        self.assertIn("assignee_not_in_team", error_codes(caught.exception))
        self.task.refresh_from_db()
        self.assertIsNone(self.task.assignee)

    def test_team_member_can_be_assigned(self):
        add_team_member(self.team, self.member)

        assign_task(task=self.task, assignee=self.member, actor=self.owner)

        self.task.refresh_from_db()
        self.assertEqual(self.task.assignee, self.member)

    def test_inactive_team_assignment_is_not_eligible(self):
        assignment = add_team_member(self.team, self.member)
        assignment.is_active = False
        assignment.save(update_fields=["is_active", "updated_at"])

        with self.assertRaises(ValidationError):
            assign_task(task=self.task, assignee=self.member, actor=self.owner)

    def test_assignee_from_another_organization_is_refused(self):
        other_owner = make_user("other@example.com")
        make_org("Other", other_owner)

        with self.assertRaises(ValidationError):
            assign_task(task=self.task, assignee=other_owner, actor=self.owner)

    def test_a_person_removed_from_the_team_loses_eligibility(self):
        assignment = add_team_member(self.team, self.member)
        assignment.delete()

        with self.assertRaises(ValidationError):
            assign_task(task=self.task, assignee=self.member, actor=self.owner)

    def test_assigning_a_teamless_legacy_task_is_refused(self):
        legacy = make_task(self.organization, self.project, self.owner, team=self.team)
        Task.objects.filter(pk=legacy.pk).update(team=None)
        add_team_member(self.team, self.member)

        with self.assertRaises(ValidationError) as caught:
            assign_task(task=legacy, assignee=self.member, actor=self.owner)

        self.assertIn("team_required", error_codes(caught.exception))
        legacy.refresh_from_db()
        self.assertIsNone(legacy.assignee)

    def test_clearing_an_unassigned_legacy_task_is_a_no_op(self):
        legacy = make_task(self.organization, self.project, self.owner, team=self.team)
        Task.objects.filter(pk=legacy.pk).update(team=None, assignee=None)

        result = assign_task(task=legacy, assignee=None, actor=self.owner)

        self.assertIsNone(result.assignee)

    def test_clearing_an_assignee_is_allowed(self):
        add_team_member(self.team, self.member)
        assign_task(task=self.task, assignee=self.member, actor=self.owner)

        assign_task(task=self.task, assignee=None, actor=self.owner)

        self.task.refresh_from_db()
        self.assertIsNone(self.task.assignee)


# --- Lifecycle ---------------------------------------------------------------


class TeamLifecycleTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)

    def test_a_team_with_tasks_cannot_be_deleted(self):
        make_task(self.organization, self.project, self.owner, team=self.team)

        with self.assertRaises(ProtectedError):
            self.team.delete()

        self.assertTrue(Team.objects.filter(pk=self.team.pk).exists())

    def test_a_team_without_tasks_can_be_deleted(self):
        self.team.delete()

        self.assertFalse(Team.objects.filter(pk=self.team.pk).exists())

    def test_tasks_have_exactly_one_responsible_team_field(self):
        team_relations = [
            field
            for field in Task._meta.get_fields()
            if field.is_relation
            and getattr(field.related_model, "__name__", "") == "Team"
            and field.many_to_one
        ]

        self.assertEqual([field.name for field in team_relations], ["team"])


# --- Forms and views --------------------------------------------------------


class TaskTeamFormTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)
        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)
        add_team_member(self.team, self.member)

    def payload(self, **overrides):
        data = {
            "title": "Form task",
            "description": "",
            "project": str(self.project.pk),
            "team": str(self.team.pk),
            "priority": "medium",
            "assignee": "",
            "due_date": "",
        }
        data.update(overrides)
        return data

    def test_form_requires_a_team_for_a_new_task(self):
        form = TaskForm(data=self.payload(team=""), organization=self.organization)

        self.assertFalse(form.is_valid())
        self.assertIn("team", form.errors)

    def test_form_offers_only_connected_teams(self):
        detached = make_team(self.organization, name="Detached", creator=self.owner)

        form = TaskForm(data=self.payload(), organization=self.organization)

        teams = set(form.fields["team"].queryset)
        self.assertIn(self.team, teams)
        self.assertNotIn(detached, teams)

    def test_form_rejects_a_team_the_project_is_not_connected_to(self):
        detached = make_team(self.organization, name="Detached", creator=self.owner)

        form = TaskForm(
            data=self.payload(team=str(detached.pk)), organization=self.organization
        )

        # The field-level choice filter refuses it before ``clean()`` runs, so
        # the message is the generic invalid-choice one; either way the form is
        # invalid and nothing is written.
        self.assertFalse(form.is_valid())
        self.assertIn("team", form.errors)
        self.assertNotIn(detached, form.fields["team"].queryset)

    def test_form_rejects_an_assignee_outside_the_team(self):
        outsider = make_user("outsider@example.com")
        add_member(self.organization, outsider)

        form = TaskForm(
            data=self.payload(assignee=str(outsider.pk)), organization=self.organization
        )

        self.assertFalse(form.is_valid())
        self.assertIn("assignee", form.errors)

    def test_form_accepts_a_team_member_assignee(self):
        form = TaskForm(
            data=self.payload(assignee=str(self.member.pk)),
            organization=self.organization,
        )

        self.assertTrue(form.is_valid(), form.errors)

    def test_create_view_writes_the_team(self):
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

        response = self.client.post(reverse("tasks:create"), self.payload())

        self.assertEqual(response.status_code, 302)
        task = Task.objects.get(title="Form task")
        self.assertEqual(task.team, self.team)

    def test_create_view_without_a_team_creates_nothing(self):
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

        response = self.client.post(reverse("tasks:create"), self.payload(team=""))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Task.objects.exists())

    def test_team_change_endpoint_rejects_a_detached_team(self):
        task = make_task(self.organization, self.project, self.owner, team=self.team)
        detached = make_team(self.organization, name="Detached", creator=self.owner)
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

        response = self.client.post(
            reverse("tasks:set_team", kwargs={"pk": task.pk}),
            {"team": str(detached.pk)},
        )

        self.assertEqual(response.status_code, 404)
        task.refresh_from_db()
        self.assertEqual(task.team, self.team)

    def test_team_change_endpoint_rejects_a_foreign_team(self):
        task = make_task(self.organization, self.project, self.owner, team=self.team)
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign = make_team(other_org, name="Foreign", creator=other_owner)
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

        response = self.client.post(
            reverse("tasks:set_team", kwargs={"pk": task.pk}),
            {"team": str(foreign.pk)},
        )

        self.assertEqual(response.status_code, 404)
        task.refresh_from_db()
        self.assertEqual(task.team, self.team)

    def test_team_change_endpoint_updates_the_task(self):
        task = make_task(self.organization, self.project, self.owner, team=self.team)
        support = make_team(self.organization, name="Support", creator=self.owner)
        connect_team(self.project, support)
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

        response = self.client.post(
            reverse("tasks:set_team", kwargs={"pk": task.pk}),
            {"team": str(support.pk)},
        )

        self.assertEqual(response.status_code, 302)
        task.refresh_from_db()
        self.assertEqual(task.team, support)


# --- API --------------------------------------------------------------------


class ApiTaskTeamTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)
        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)
        add_team_member(self.team, self.member)
        self.client.force_login(self.owner)
        self.list_url = reverse(
            "api-v1:task-list", kwargs={"org_slug": self.organization.slug}
        )

    def test_create_requires_a_team(self):
        response = self.client.post(
            self.list_url,
            {"title": "No team", "project": str(self.project.pk)},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["team_id"], ["A responsible team is required."]
        )
        self.assertFalse(Task.objects.exists())

    def test_create_returns_the_nested_team(self):
        response = self.client.post(
            self.list_url,
            {
                "title": "With team",
                "project": str(self.project.pk),
                "team_id": str(self.team.pk),
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["team"]["id"], str(self.team.pk))

    def test_create_rejects_a_team_not_connected_to_the_project(self):
        detached = make_team(self.organization, name="Detached", creator=self.owner)

        response = self.client.post(
            self.list_url,
            {
                "title": "Detached",
                "project": str(self.project.pk),
                "team_id": str(detached.pk),
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("team_id", response.json())

    def test_create_rejects_a_team_from_another_organization(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign = make_team(other_org, name="Foreign", creator=other_owner)

        response = self.client.post(
            self.list_url,
            {
                "title": "Foreign",
                "project": str(self.project.pk),
                "team_id": str(foreign.pk),
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertNotIn("Foreign", response.content.decode())

    def test_create_rejects_an_assignee_outside_the_team(self):
        outsider = make_user("outsider@example.com")
        add_member(self.organization, outsider)

        response = self.client.post(
            self.list_url,
            {
                "title": "Outsider",
                "project": str(self.project.pk),
                "team_id": str(self.team.pk),
                "assignee_id": str(outsider.pk),
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("assignee_id", response.json())

    def test_patch_changes_the_team(self):
        task = make_task(self.organization, self.project, self.owner, team=self.team)
        support = make_team(self.organization, name="Support", creator=self.owner)
        connect_team(self.project, support)

        response = self.client.patch(
            reverse(
                "api-v1:task-detail",
                kwargs={"org_slug": self.organization.slug, "pk": task.pk},
            ),
            {"team_id": str(support.pk)},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        task.refresh_from_db()
        self.assertEqual(task.team, support)

    def test_patch_refuses_to_unset_the_team(self):
        task = make_task(self.organization, self.project, self.owner, team=self.team)

        response = self.client.patch(
            reverse(
                "api-v1:task-detail",
                kwargs={"org_slug": self.organization.slug, "pk": task.pk},
            ),
            {"team_id": None},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        task.refresh_from_db()
        self.assertEqual(task.team, self.team)

    def test_assign_endpoint_rejects_a_non_team_member(self):
        task = make_task(self.organization, self.project, self.owner, team=self.team)
        outsider = make_user("outsider@example.com")
        add_member(self.organization, outsider)

        response = self.client.post(
            reverse(
                "api-v1:task-assign",
                kwargs={"org_slug": self.organization.slug, "pk": task.pk},
            ),
            {"assignee_id": str(outsider.pk)},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 404)
        task.refresh_from_db()
        self.assertIsNone(task.assignee)


# --- Tenant isolation -------------------------------------------------------


class TaskTeamIsolationTests(TestCase):
    def setUp(self):
        self.alice = make_user("alice@example.com")
        self.bob = make_user("bob@example.com")
        self.org_a = make_org("Alpha", self.alice)
        self.org_b = make_org("Beta", self.bob)
        self.project_a = make_project(self.org_a, self.alice)
        self.team_a = make_team(self.org_a, name="Alpha team", creator=self.alice)
        connect_team(self.project_a, self.team_a)
        self.task_a = make_task(
            self.org_a, self.project_a, self.alice, team=self.team_a
        )
        self.project_b = make_project(self.org_b, self.bob)
        self.team_b = make_team(self.org_b, name="Beta team", creator=self.bob)
        connect_team(self.project_b, self.team_b)

    def login(self, user, organization):
        self.client.force_login(user)
        session = self.client.session
        session[SESSION_KEY] = str(organization.pk)
        session.save()

    def test_cross_tenant_team_change_is_404(self):
        self.login(self.bob, self.org_b)

        response = self.client.post(
            reverse("tasks:set_team", kwargs={"pk": self.task_a.pk}),
            {"team": str(self.team_b.pk)},
        )

        self.assertEqual(response.status_code, 404)
        self.task_a.refresh_from_db()
        self.assertEqual(self.task_a.team, self.team_a)

    def test_cross_tenant_task_assignment_is_404(self):
        self.login(self.bob, self.org_b)

        response = self.client.post(
            reverse("tasks:assign", kwargs={"pk": self.task_a.pk}),
            {"assignee": str(self.bob.pk)},
        )

        self.assertEqual(response.status_code, 404)

    def test_cross_tenant_task_edit_is_404(self):
        self.login(self.bob, self.org_b)

        response = self.client.post(
            reverse("tasks:update", kwargs={"pk": self.task_a.pk}),
            {
                "title": "Hijacked",
                "description": "",
                "project": str(self.project_a.pk),
                "team": str(self.team_a.pk),
                "priority": "medium",
                "assignee": "",
                "due_date": "",
            },
        )

        self.assertEqual(response.status_code, 404)
        self.task_a.refresh_from_db()
        self.assertNotEqual(self.task_a.title, "Hijacked")

    def test_task_detail_lists_only_the_projects_connected_teams(self):
        self.login(self.alice, self.org_a)

        response = self.client.get(
            reverse("tasks:detail", kwargs={"pk": self.task_a.pk})
        )

        self.assertEqual(response.status_code, 200)
        teams = set(response.context["connected_teams"])
        self.assertIn(self.team_a, teams)
        self.assertNotIn(self.team_b, teams)


# --- Reconciliation report --------------------------------------------------


class ReportTaskTeamsTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)
        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)

    def report(self, *args):
        out, err = StringIO(), StringIO()
        call_command("report_task_teams", *args, stdout=out, stderr=err)
        return out.getvalue(), err.getvalue()

    def test_clean_data_reports_nothing(self):
        make_task(self.organization, self.project, self.owner, team=self.team)

        out, err = self.report()

        self.assertIn("inspected=1 valid=1 reported=0", err)
        self.assertNotIn("no_connected_team", out)

    def test_task_without_a_team_and_without_a_connected_team(self):
        empty_project = make_project(self.organization, self.owner, name="Empty")
        task = make_task(self.organization, empty_project, self.owner)
        # The factory connected a team; remove it and the task's team to model
        # a row that pre-dates the reconciliation.
        Task.objects.filter(pk=task.pk).update(team=None)
        ProjectTeam.objects.filter(project=empty_project).delete()

        out, err = self.report()

        self.assertIn("no_connected_team=1", err)
        self.assertIn(str(task.pk), out)
        self.assertIn("no_connected_team", out)

    def test_task_without_a_team_and_one_connected_team_is_reconcilable(self):
        task = make_task(self.organization, self.project, self.owner)
        Task.objects.filter(pk=task.pk).update(team=None)

        out, err = self.report()

        self.assertIn("unassigned_reconcilable=1", err)
        self.assertIn(str(task.pk), out)

    def test_task_without_a_team_and_two_connected_teams_is_ambiguous(self):
        support = make_team(self.organization, name="Support", creator=self.owner)
        connect_team(self.project, support)
        task = make_task(self.organization, self.project, self.owner)
        Task.objects.filter(pk=task.pk).update(team=None)

        out, err = self.report()

        self.assertIn("ambiguous_team=1", err)
        self.assertIn("ambiguous_team", out)

    def test_team_not_connected_to_the_project_is_reported(self):
        task = make_task(self.organization, self.project, self.owner, team=self.team)
        ProjectTeam.objects.filter(project=self.project, team=self.team).delete()

        out, err = self.report()

        self.assertIn("team_not_connected=1", err)
        self.assertIn(str(task.pk), out)
        self.assertIn(str(self.team.pk), out)

    def test_assignee_outside_the_team_is_reported(self):
        task = make_task(self.organization, self.project, self.owner, team=self.team)
        # A direct write can leave this state; the service cannot.
        Task.objects.filter(pk=task.pk).update(assignee=self.member)

        out, err = self.report()

        self.assertIn("assignee_not_in_team=1", err)
        self.assertIn(str(task.pk), out)

    def test_cross_tenant_team_is_reported(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign = make_team(other_org, name="Foreign", creator=other_owner)
        task = make_task(self.organization, self.project, self.owner, team=self.team)
        # Simulate a pre-existing cross-tenant value the model would refuse.
        Task.objects.filter(pk=task.pk).update(team=foreign)

        out, err = self.report()

        self.assertIn("cross_org_team=1", err)
        self.assertIn(str(foreign.pk), out)

    def test_a_foreign_only_candidate_is_not_reconcilable(self):
        """Remediation through `set_task_team()` could never succeed."""
        remote_owner = make_user("remote@example.com")
        remote_org = make_org("Remote", remote_owner)
        foreign = make_team(remote_org, name="Remote team", creator=remote_owner)
        empty_project = make_project(self.organization, self.owner, name="Empty")
        task = make_task(self.organization, empty_project, self.owner)
        Task.objects.filter(pk=task.pk).update(team=None)
        ProjectTeam.objects.filter(project=empty_project).delete()
        # A direct write can leave the pair the service refuses to create.
        ProjectTeam.objects.create(project=empty_project, team=foreign)

        out, err = self.report()

        self.assertIn("cross_org_team=1", err)
        self.assertNotIn("unassigned_reconcilable=1", err)
        self.assertIn(str(task.pk), out)

    def test_a_foreign_candidate_does_not_hide_the_local_one(self):
        remote_owner = make_user("remote@example.com")
        remote_org = make_org("Remote", remote_owner)
        foreign = make_team(remote_org, name="Remote team", creator=remote_owner)
        task = make_task(self.organization, self.project, self.owner)
        Task.objects.filter(pk=task.pk).update(team=None)
        ProjectTeam.objects.create(project=self.project, team=foreign)

        _out, err = self.report()

        self.assertIn("unassigned_reconcilable=1", err)

    def test_an_inactive_organization_membership_is_reported(self):
        """Team membership alone is not eligibility."""
        task = make_task(self.organization, self.project, self.owner, team=self.team)
        add_team_member(self.team, self.member)
        Task.objects.filter(pk=task.pk).update(assignee=self.member)
        Membership.objects.filter(
            organization=self.organization, user=self.member
        ).update(is_active=False)

        _out, err = self.report()

        self.assertIn("assignee_not_in_team=1", err)

    def test_team_memberships_are_loaded_only_for_the_teams_in_scope(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        other_team = make_team(other_org, name="Other team", creator=other_owner)
        outsider = make_user("outsider@example.com")
        add_member(other_org, outsider)
        add_team_member(other_team, outsider)
        add_team_member(self.team, self.member)
        make_task(self.organization, self.project, self.owner, team=self.team)

        members = ReportCommand()._team_members({self.team.pk})

        self.assertIn(self.member.pk, members[self.team.pk])
        self.assertNotIn(other_team.pk, members)

    def test_report_is_read_only(self):
        task = make_task(self.organization, self.project, self.owner, team=self.team)
        Task.objects.filter(pk=task.pk).update(team=None)
        before = Task.objects.values_list("pk", "team_id").order_by("pk").first()

        self.report()

        self.assertEqual(
            Task.objects.values_list("pk", "team_id").order_by("pk").first(), before
        )

    def test_report_is_idempotent(self):
        task = make_task(self.organization, self.project, self.owner)
        Task.objects.filter(pk=task.pk).update(team=None)

        first = self.report()
        second = self.report()

        self.assertEqual(first, second)

    def test_organization_scope_and_unknown_slug(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        other_project = make_project(other_org, other_owner, name="Other")
        other_team = make_team(other_org, name="Other team", creator=other_owner)
        connect_team(other_project, other_team)
        foreign_task = make_task(other_org, other_project, other_owner, team=other_team)
        Task.objects.filter(pk=foreign_task.pk).update(team=None)
        ProjectTeam.objects.filter(project=other_project).delete()

        out, err = self.report("--organization", self.organization.slug)

        self.assertIn("inspected=0", err)
        self.assertNotIn(str(foreign_task.pk), out)

        with self.assertRaises(CommandError):
            self.report("--organization", "does-not-exist")

    def test_csv_output(self):
        task = make_task(self.organization, self.project, self.owner)
        Task.objects.filter(pk=task.pk).update(team=None)

        out, _err = self.report("--format", "csv")

        header, row = out.strip().splitlines()
        self.assertEqual(header, "organization,project_id,task_id,team_id,reason")
        self.assertIn(str(task.pk), row)
        self.assertIn("unassigned_reconcilable", row)

    def test_report_prints_no_titles_or_email_addresses(self):
        task = make_task(
            self.organization,
            self.project,
            self.owner,
            title="Secret payroll migration",
            team=self.team,
        )
        Task.objects.filter(pk=task.pk).update(team=None)

        out, err = self.report()

        self.assertNotIn("Secret payroll migration", out + err)
        self.assertNotIn("owner@example.com", out + err)


# --- A departed assignee does not freeze the task (review fix 1) -------------


class DepartedAssigneeLifecycleTests(TestCase):
    """Eligibility is a time-dependent rule, not a row invariant.

    The reported regression: a person left the responsible team, and every
    status change on a task they still held was refused because ``Task.clean()``
    re-checked them on the way through ``full_clean()``.
    """

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)
        self.support = make_team(self.organization, name="Support", creator=self.owner)
        connect_team(self.project, self.support)
        self.member = make_user("member@example.com")
        self.membership = add_member(self.organization, self.member)
        add_team_member(self.team, self.member)
        self.task = make_task(
            self.organization, self.project, self.owner, team=self.team
        )
        assign_task(task=self.task, assignee=self.member, actor=self.owner)

    def _remove_the_assignee(self):
        """Revoke the membership through the real service, not a direct write."""
        acting = Membership.objects.get(organization=self.organization, user=self.owner)
        remove_member(membership=self.membership, acting_membership=acting)

    def _login(self):
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def test_a_status_transition_succeeds_and_preserves_the_assignee(self):
        self._remove_the_assignee()

        change_task_status(task=self.task, new_status=TaskStatus.TODO, actor=self.owner)
        change_task_status(
            task=self.task, new_status=TaskStatus.IN_PROGRESS, actor=self.owner
        )

        self.task.refresh_from_db()
        self.assertEqual(self.task.status, TaskStatus.IN_PROGRESS)
        self.assertEqual(self.task.assignee, self.member)

    def test_completing_a_task_held_by_a_departed_member_is_allowed(self):
        self._remove_the_assignee()
        change_task_status(task=self.task, new_status=TaskStatus.TODO, actor=self.owner)
        change_task_status(
            task=self.task, new_status=TaskStatus.IN_PROGRESS, actor=self.owner
        )
        change_task_status(task=self.task, new_status=TaskStatus.DONE, actor=self.owner)

        self.task.refresh_from_db()
        self.assertEqual(self.task.status, TaskStatus.DONE)
        self.assertEqual(self.task.assignee, self.member)
        self.assertIsNotNone(self.task.completed_at)

    def test_the_status_endpoint_still_works_for_the_departed_assignee(self):
        self._remove_the_assignee()
        change_task_status(task=self.task, new_status=TaskStatus.TODO, actor=self.owner)
        self._login()

        response = self.client.post(
            reverse("tasks:change_status", kwargs={"pk": self.task.pk}),
            {"status": TaskStatus.IN_PROGRESS},
        )

        self.assertEqual(response.status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, TaskStatus.IN_PROGRESS)
        self.assertEqual(self.task.assignee, self.member)

    def test_new_assignment_of_the_departed_member_is_still_refused(self):
        other = make_task(self.organization, self.project, self.owner, team=self.team)
        self._remove_the_assignee()

        with self.assertRaises(ValidationError) as caught:
            assign_task(task=other, assignee=self.member, actor=self.owner)

        self.assertIn("assignee", caught.exception.message_dict)
        other.refresh_from_db()
        self.assertIsNone(other.assignee)

    def test_reassignment_to_another_eligible_member_succeeds(self):
        replacement = make_user("replacement@example.com")
        add_member(self.organization, replacement)
        add_team_member(self.team, replacement)
        self._remove_the_assignee()

        assign_task(task=self.task, assignee=replacement, actor=self.owner)

        self.task.refresh_from_db()
        self.assertEqual(self.task.assignee, replacement)

    def test_changing_the_team_requires_an_explicit_decision(self):
        self._remove_the_assignee()

        with self.assertRaises(ValidationError) as caught:
            set_task_team(task=self.task, team=self.support, actor=self.owner)

        self.assertIn("assignee_not_in_team", error_codes(caught.exception))
        self.task.refresh_from_db()
        self.assertEqual(self.task.team, self.team)
        self.assertEqual(self.task.assignee, self.member)

        updated = set_task_team(
            task=self.task, team=self.support, actor=self.owner, clear_assignee=True
        )

        self.assertEqual(updated.team, self.support)
        self.assertIsNone(updated.assignee)

    def test_an_unrelated_edit_keeps_the_departed_assignee(self):
        self._remove_the_assignee()

        update_task(task=self.task, actor=self.owner, changes={"title": "Renamed"})

        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Renamed")
        self.assertEqual(self.task.assignee, self.member)

    def test_the_edit_form_keeps_the_departed_assignee(self):
        self._remove_the_assignee()
        self._login()

        response = self.client.post(
            reverse("tasks:update", kwargs={"pk": self.task.pk}),
            {
                "title": "Renamed by the form",
                "description": "",
                "project": str(self.project.pk),
                "team": str(self.team.pk),
                "priority": "medium",
                "assignee": str(self.member.pk),
                "due_date": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Renamed by the form")
        self.assertEqual(self.task.assignee, self.member)

    def test_a_patch_of_unrelated_fields_keeps_the_departed_assignee(self):
        self._remove_the_assignee()
        self._login()

        response = self.client.patch(
            reverse(
                "api-v1:task-detail",
                kwargs={"org_slug": self.organization.slug, "pk": self.task.pk},
            ),
            {"title": "Renamed by the API"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Renamed by the API")
        self.assertEqual(self.task.assignee, self.member)

    def test_task_clean_accepts_the_historical_assignment(self):
        """`Task.clean()` keeps structure, not eligibility."""
        self._remove_the_assignee()

        Task.objects.get(pk=self.task.pk).full_clean()

    def test_structure_is_still_enforced(self):
        self._remove_the_assignee()
        ProjectTeam.objects.filter(project=self.project, team=self.team).delete()

        with self.assertRaises(ValidationError) as caught:
            Task.objects.get(pk=self.task.pk).full_clean()

        self.assertIn("team", caught.exception.message_dict)

    def test_the_admin_form_refuses_a_new_ineligible_assignee(self):
        self._remove_the_assignee()
        data = {
            "organization": str(self.organization.pk),
            "project": str(self.project.pk),
            "team": str(self.team.pk),
            "title": "Admin task",
            "description": "",
            "status": TaskStatus.BACKLOG,
            "priority": "medium",
            "assignee": str(self.member.pk),
            "created_by": "",
            "due_date": "",
            "completed_at": "",
        }

        form = TaskAdminForm(data=data)

        self.assertFalse(form.is_valid())
        self.assertIn("assignee", form.errors)


# --- A retained assignee is re-validated on both conditions -----------------


class RetainedAssigneeEligibilityTests(TestCase):
    """A team change re-decides eligibility, so it checks both conditions.

    Keeping the assignee while the responsible team moves is an
    eligibility-sensitive operation even though the person field does not
    change: ``assignee ∈ new team`` was checked alone, so someone whose
    organization membership had been revoked kept the task through the move.
    The state below (active team assignment, inactive organization membership)
    is exactly the one the reconciliation report lists and the read-time
    resolver will deny in Phase 6.
    """

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)
        self.support = make_team(self.organization, name="Support", creator=self.owner)
        connect_team(self.project, self.support)
        self.member = make_user("member@example.com")
        self.membership = add_member(self.organization, self.member)
        add_team_member(self.team, self.member)
        add_team_member(self.support, self.member)
        self.task = make_task(
            self.organization, self.project, self.owner, team=self.team
        )
        assign_task(task=self.task, assignee=self.member, actor=self.owner)
        # `assign_task` refetches the row under its lock; keep the fixture in
        # step so the form below sees the task as actually assigned.
        self.task.refresh_from_db()

    def _revoke_organization_membership(self):
        """Leave the team assignments active: only the organization check fails."""
        Membership.objects.filter(pk=self.membership.pk).update(is_active=False)

    def _login(self):
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def test_an_eligible_assignee_is_retained_across_a_team_change(self):
        updated = set_task_team(task=self.task, team=self.support, actor=self.owner)

        self.assertEqual(updated.team, self.support)
        self.assertEqual(updated.assignee, self.member)
        activity = Activity.objects.get(task=self.task, verb=ActivityVerb.TEAM_ASSIGNED)
        self.assertTrue(activity.metadata["assignee_retained"])

    def test_set_task_team_refuses_the_ineligible_retained_assignee(self):
        self._revoke_organization_membership()

        with self.assertRaises(ValidationError) as caught:
            set_task_team(task=self.task, team=self.support, actor=self.owner)

        self.assertIn(
            "organization member", caught.exception.message_dict["assignee"][0]
        )
        self.task.refresh_from_db()
        self.assertEqual(self.task.team, self.team)
        self.assertEqual(self.task.assignee, self.member)

    def test_update_task_refuses_the_ineligible_retained_assignee(self):
        self._revoke_organization_membership()

        with self.assertRaises(ValidationError) as caught:
            update_task(
                task=self.task, actor=self.owner, changes={"team": self.support}
            )

        self.assertIn(
            "organization member", caught.exception.message_dict["assignee"][0]
        )
        self.task.refresh_from_db()
        self.assertEqual(self.task.team, self.team)
        self.assertEqual(self.task.assignee, self.member)

    def test_the_form_refuses_the_team_change_that_retains_the_assignee(self):
        self._revoke_organization_membership()

        form = TaskForm(
            instance=self.task,
            organization=self.organization,
            data={
                "title": self.task.title,
                "description": "",
                "project": str(self.project.pk),
                "team": str(self.support.pk),
                "priority": "medium",
                "assignee": str(self.member.pk),
                "due_date": "",
            },
        )

        self.assertFalse(form.is_valid())
        self.assertIn("organization member", form.errors["assignee"][0])

    def test_the_api_refuses_the_equivalent_patch(self):
        self._revoke_organization_membership()
        self._login()

        response = self.client.patch(
            reverse(
                "api-v1:task-detail",
                kwargs={"org_slug": self.organization.slug, "pk": self.task.pk},
            ),
            {"team_id": str(self.support.pk)},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("organization", response.json()["assignee_id"][0])
        self.task.refresh_from_db()
        self.assertEqual(self.task.team, self.team)
        self.assertEqual(self.task.assignee, self.member)

    def test_a_new_assignment_without_an_active_membership_is_still_refused(self):
        other = make_task(self.organization, self.project, self.owner, team=self.team)
        self._revoke_organization_membership()

        with self.assertRaises(ValidationError):
            assign_task(task=other, assignee=self.member, actor=self.owner)

        other.refresh_from_db()
        self.assertIsNone(other.assignee)

    def test_explicitly_clearing_the_assignee_is_allowed(self):
        self._revoke_organization_membership()

        updated = set_task_team(
            task=self.task,
            team=self.support,
            actor=self.owner,
            clear_assignee=True,
        )

        self.assertEqual(updated.team, self.support)
        self.assertIsNone(updated.assignee)

    def test_an_explicit_clear_through_update_task_is_allowed(self):
        self._revoke_organization_membership()

        updated = update_task(
            task=self.task,
            actor=self.owner,
            changes={"team": self.support, "assignee": None},
        )

        self.assertEqual(updated.team, self.support)
        self.assertIsNone(updated.assignee)

    def test_replacing_the_assignee_with_an_eligible_user_succeeds(self):
        replacement = make_user("replacement@example.com")
        add_member(self.organization, replacement)
        add_team_member(self.support, replacement)
        self._revoke_organization_membership()

        updated = update_task(
            task=self.task,
            actor=self.owner,
            changes={"team": self.support, "assignee": replacement},
        )

        self.assertEqual(updated.team, self.support)
        self.assertEqual(updated.assignee, replacement)

    def test_an_unrelated_edit_and_a_status_change_still_work(self):
        self._revoke_organization_membership()

        update_task(task=self.task, actor=self.owner, changes={"title": "Renamed"})
        change_task_status(task=self.task, new_status=TaskStatus.TODO, actor=self.owner)

        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Renamed")
        self.assertEqual(self.task.status, TaskStatus.TODO)
        self.assertEqual(self.task.assignee, self.member)


# --- Activity metadata for an assignee that changes with the team -----------


class TeamAssignmentMetadataTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)
        self.support = make_team(self.organization, name="Support", creator=self.owner)
        connect_team(self.project, self.support)
        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)
        add_team_member(self.team, self.member)
        self.replacement = make_user("replacement@example.com")
        add_member(self.organization, self.replacement)
        add_team_member(self.support, self.replacement)
        self.task = make_task(
            self.organization, self.project, self.owner, team=self.team
        )

    def metadata(self):
        return Activity.objects.get(
            task=self.task, verb=ActivityVerb.TEAM_ASSIGNED
        ).metadata

    def test_combined_team_and_assignee_update_records_a_replacement(self):
        assign_task(task=self.task, assignee=self.member, actor=self.owner)

        update_task(
            task=self.task,
            actor=self.owner,
            changes={"team": self.support, "assignee": self.replacement},
        )

        metadata = self.metadata()
        self.assertTrue(metadata["assignee_replaced"])
        self.assertFalse(metadata["assignee_cleared"])
        self.assertFalse(metadata["assignee_retained"])
        self.assertEqual(metadata["previous_assignee_id"], str(self.member.pk))
        self.assertEqual(metadata["assignee_id"], str(self.replacement.pk))
        self.task.refresh_from_db()
        self.assertEqual(self.task.assignee, self.replacement)

    def test_an_eligible_assignee_is_recorded_as_retained(self):
        add_team_member(self.support, self.member)
        assign_task(task=self.task, assignee=self.member, actor=self.owner)

        update_task(task=self.task, actor=self.owner, changes={"team": self.support})

        metadata = self.metadata()
        self.assertTrue(metadata["assignee_retained"])
        self.assertFalse(metadata["assignee_cleared"])
        self.assertFalse(metadata["assignee_replaced"])
        self.assertEqual(metadata["assignee_id"], str(self.member.pk))

    def test_an_explicit_clear_is_recorded_as_cleared(self):
        assign_task(task=self.task, assignee=self.member, actor=self.owner)

        update_task(
            task=self.task,
            actor=self.owner,
            changes={"team": self.support, "assignee": None},
        )

        metadata = self.metadata()
        self.assertTrue(metadata["assignee_cleared"])
        self.assertFalse(metadata["assignee_replaced"])
        self.assertFalse(metadata["assignee_retained"])
        self.assertIsNone(metadata["assignee_id"])

    def test_the_team_service_records_the_same_shape(self):
        assign_task(task=self.task, assignee=self.member, actor=self.owner)

        set_task_team(
            task=self.task,
            team=self.support,
            actor=self.owner,
            clear_assignee=True,
        )

        metadata = self.metadata()
        self.assertTrue(metadata["assignee_cleared"])
        self.assertFalse(metadata["assignee_replaced"])
        self.assertFalse(metadata["assignee_retained"])
        self.assertIsNone(metadata["assignee_id"])


# --- ProjectTeam unlink surface ---------------------------------------------


class ProjectTeamDisconnectViewTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(self.organization, name="Platform", creator=self.owner)
        connect_team(self.project, self.team)
        self.project.team = self.team
        self.project.save()
        self.member = make_user("member@example.com")
        add_member(self.organization, self.member)

    def login(self, user, organization=None):
        self.client.force_login(user)
        session = self.client.session
        session[SESSION_KEY] = str((organization or self.organization).pk)
        session.save()

    def url(self, project=None, team=None):
        return reverse(
            "projects:disconnect_team",
            kwargs={
                "pk": (project or self.project).pk,
                "team_id": (team or self.team).pk,
            },
        )

    def test_an_administrator_disconnects_a_team(self):
        self.login(self.owner)

        response = self.client.post(self.url())

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            ProjectTeam.objects.filter(project=self.project, team=self.team).exists()
        )
        self.project.refresh_from_db()
        self.assertIsNone(self.project.team_id)

    def test_a_plain_member_cannot_disconnect(self):
        self.login(self.member)

        response = self.client.post(self.url())

        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            ProjectTeam.objects.filter(project=self.project, team=self.team).exists()
        )

    def test_disconnect_is_refused_while_tasks_reference_the_team(self):
        make_task(self.organization, self.project, self.owner, team=self.team)
        self.login(self.owner)

        response = self.client.post(self.url(), follow=True)

        self.assertContains(response, "Tasks still reference this team")
        self.assertTrue(
            ProjectTeam.objects.filter(project=self.project, team=self.team).exists()
        )

    def test_a_team_from_another_organization_is_not_found(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign = make_team(other_org, name="Foreign", creator=other_owner)
        self.login(self.owner)

        response = self.client.post(self.url(team=foreign))

        self.assertEqual(response.status_code, 404)
        self.assertTrue(
            ProjectTeam.objects.filter(project=self.project, team=self.team).exists()
        )

    def test_a_team_this_project_is_not_connected_to_is_not_found(self):
        detached = make_team(self.organization, name="Detached", creator=self.owner)
        self.login(self.owner)

        response = self.client.post(self.url(team=detached))

        self.assertEqual(response.status_code, 404)

    def test_a_project_from_another_organization_is_not_found(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        other_project = make_project(other_org, other_owner, name="Other")
        other_team = make_team(other_org, name="Other team", creator=other_owner)
        connect_team(other_project, other_team)
        self.login(self.owner)

        response = self.client.post(self.url(project=other_project, team=other_team))

        self.assertEqual(response.status_code, 404)
        self.assertTrue(
            ProjectTeam.objects.filter(project=other_project, team=other_team).exists()
        )

    def test_the_endpoint_is_post_only(self):
        self.login(self.owner)

        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 405)
        self.assertTrue(
            ProjectTeam.objects.filter(project=self.project, team=self.team).exists()
        )


# --- Disconnect versus task creation (review fix 2) -------------------------


class ProjectTeamDisconnectRaceTests(TransactionTestCase):
    """The project row lock, exercised on PostgreSQL with two connections.

    ``create_task`` holds the project lock while it validates the constraint
    pair and inserts the task. The rival thread below therefore has to wait; by
    the time it can read the tasks, the one in flight has committed and the
    disconnect is refused. Without the lock it would delete the link and leave
    a committed task pointing at a disconnected team.
    """

    def setUp(self):
        self.owner = make_user("owner@example.com")
        # Built without `create_organization()`: a TransactionTestCase runs after
        # the migration data has been flushed, so it cannot rely on the seeded
        # access roles that the organization service provisions.
        self.organization = Organization.objects.create(
            name="Acme", slug="acme", description=""
        )
        self.team = Team.objects.create(
            organization=self.organization, name="Platform", created_by=self.owner
        )
        self.project = Project.objects.create(
            organization=self.organization, name="Apollo", created_by=self.owner
        )
        connect_team(self.project, self.team)

    def test_disconnect_cannot_commit_between_the_check_and_the_task_insert(self):
        entered = threading.Event()
        release = threading.Event()
        outcome: dict = {}
        real_record_activity = task_services.record_activity

        def blocking_record_activity(*args, **kwargs):
            # The task row is inserted and the project lock is held here; the
            # activity write is the last step of the transaction.
            entered.set()
            release.wait(10)
            return real_record_activity(*args, **kwargs)

        def create():
            try:
                create_task(
                    organization=self.organization,
                    project=self.project,
                    team=self.team,
                    title="Racing task",
                    actor=self.owner,
                )
                outcome["created"] = True
            finally:
                connection.close()

        def disconnect():
            try:
                disconnect_team_from_project(
                    project=Project.objects.get(pk=self.project.pk), team=self.team
                )
                outcome["disconnected"] = True
            except ValidationError as exc:
                outcome["refused"] = exc
            finally:
                connection.close()

        with mock.patch.object(
            task_services, "record_activity", blocking_record_activity
        ):
            creator = threading.Thread(target=create)
            creator.start()
            self.assertTrue(
                entered.wait(10), "create_task never reached the activity write"
            )
            rival = threading.Thread(target=disconnect)
            rival.start()
            rival.join(timeout=1.0)
            self.assertTrue(
                rival.is_alive(), "the disconnect did not wait for the project lock"
            )
            release.set()
            creator.join(15)
            rival.join(15)

        self.assertTrue(outcome.get("created"), outcome)
        self.assertIn("refused", outcome)
        self.assertIn("team_has_tasks", error_codes(outcome["refused"]))
        self.assertFalse(outcome.get("disconnected", False))
        self.assertTrue(
            ProjectTeam.objects.filter(project=self.project, team=self.team).exists()
        )
        self.assertEqual(Task.objects.filter(team=self.team).count(), 1)


class MembershipRevocationRaceTests(TransactionTestCase):
    """The membership lock, exercised on PostgreSQL with two connections.

    A team change that keeps the assignee re-decides eligibility, so it takes
    the same ``Membership`` → ``TeamMembership`` locks ``remove_member()``
    takes. The revocation below holds the ``Membership`` row while the change
    runs: the change must wait, then read the revoked row and refuse. A check
    on the new team alone would not wait — it would read the still-active team
    assignment and commit a retained assignee whose organization membership was
    gone.
    """

    def setUp(self):
        self.owner = make_user("owner@example.com")
        # Built without `create_organization()`: a TransactionTestCase runs after
        # the migration data has been flushed, so it cannot rely on the seeded
        # system roles the organization service copies into a tenant.
        self.organization = Organization.objects.create(
            name="Acme", slug="acme", description=""
        )
        self.organization_role = AccessRole.objects.create(
            organization=self.organization,
            key="member",
            name="Member",
            scope_type="organization",
            is_system=True,
        )
        self.team_role = AccessRole.objects.create(
            organization=self.organization,
            key="team_member",
            name="Team member",
            scope_type="team",
            is_system=True,
        )
        self.team = Team.objects.create(
            organization=self.organization, name="Platform", created_by=self.owner
        )
        self.support = Team.objects.create(
            organization=self.organization, name="Support", created_by=self.owner
        )
        self.project = Project.objects.create(
            organization=self.organization, name="Apollo", created_by=self.owner
        )
        connect_team(self.project, self.team)
        connect_team(self.project, self.support)
        self.member = make_user("member@example.com")
        self.membership = Membership.objects.create(
            organization=self.organization,
            user=self.member,
            organization_role=self.organization_role,
            legacy_role="member",
        )
        TeamMembership.objects.create(
            team=self.team, user=self.member, role=self.team_role
        )
        TeamMembership.objects.create(
            team=self.support, user=self.member, role=self.team_role
        )
        self.task = create_task(
            organization=self.organization,
            project=self.project,
            team=self.team,
            title="Racing task",
            actor=self.owner,
        )
        # The assignment is not the operation under test; writing it directly
        # keeps the race about the team change.
        Task.objects.filter(pk=self.task.pk).update(assignee=self.member)

    def test_a_revocation_cannot_commit_between_the_check_and_the_team_change(self):
        locked = threading.Event()
        release = threading.Event()
        outcome: dict = {}
        self.addCleanup(release.set)

        def revoke():
            try:
                with transaction.atomic():
                    membership = Membership.objects.select_for_update().get(
                        pk=self.membership.pk
                    )
                    locked.set()
                    release.wait(10)
                    # Only the organization membership is revoked, so the refusal
                    # can only come from that condition: the assignment on the
                    # new team stays active throughout.
                    membership.is_active = False
                    membership.save(update_fields=["is_active", "updated_at"])
                outcome["revoked"] = True
            finally:
                connection.close()

        def change_team():
            try:
                set_task_team(task=self.task, team=self.support, actor=self.owner)
                outcome["changed"] = True
            except ValidationError as exc:
                outcome["refused"] = exc
            finally:
                connection.close()

        revoker = threading.Thread(target=revoke)
        revoker.start()
        self.assertTrue(
            locked.wait(10), "the revocation never took the membership lock"
        )
        changer = threading.Thread(target=change_team)
        changer.start()
        changer.join(timeout=1.0)
        self.assertTrue(
            changer.is_alive(), "the team change did not wait for the membership lock"
        )
        release.set()
        revoker.join(15)
        changer.join(15)

        self.assertTrue(outcome.get("revoked"), outcome)
        self.assertNotIn("changed", outcome)
        self.assertIn("refused", outcome)
        self.assertIn(
            "organization member", outcome["refused"].message_dict["assignee"][0]
        )
        task = Task.objects.get(pk=self.task.pk)
        self.assertEqual(task.team_id, self.team.pk)
        self.assertEqual(task.assignee_id, self.member.pk)


# --- Backfill migration -----------------------------------------------------


class TaskTeamBackfillMigrationTests(TransactionTestCase):
    """Runs ``tasks.0003`` against real rows on PostgreSQL."""

    def setUp(self):
        self._migrate([SCHEMA_STATE])
        self.historical = self._historical(SCHEMA_STATE)
        self.Organization = self.historical.get_model("organizations", "Organization")
        self.Team = self.historical.get_model("teams", "Team")
        self.Project = self.historical.get_model("projects", "Project")
        self.Task = self.historical.get_model("tasks", "Task")

    def tearDown(self):
        logger = logging.getLogger(LOGGER_NAME)
        previous = logger.propagate
        logger.propagate = False
        try:
            self._migrate(self._leaf_nodes())
        finally:
            logger.propagate = previous

    # -- helpers ------------------------------------------------------------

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

    def _backfilled(self):
        return self._historical(BACKFILL_STATE)

    def _organization(self, name: str, slug: str):
        return self.Organization.objects.create(name=name, slug=slug, description="")

    def _team(self, organization, name: str):
        return self.Team.objects.create(organization_id=organization.pk, name=name)

    def _project(self, organization, name: str):
        return self.Project.objects.create(organization_id=organization.pk, name=name)

    def _link(self, project, team):
        ProjectTeam = self._backfilled().get_model("projects", "ProjectTeam")
        return ProjectTeam.objects.create(project_id=project.pk, team_id=team.pk)

    def _task(self, organization, project, title: str = "Legacy"):
        return self.Task.objects.create(
            organization_id=organization.pk,
            project_id=project.pk,
            title=title,
        )

    def _teams(self):
        Task = self._backfilled().get_model("tasks", "Task")
        return dict(Task.objects.values_list("id", "team_id"))

    def _run(self, function_name: str):
        module = import_module(BACKFILL_MODULE)
        schema_editor = SimpleNamespace(connection=connection)
        getattr(module, function_name)(self._backfilled(), schema_editor)

    # -- forward ------------------------------------------------------------

    def test_single_connected_team_is_assigned(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        project = self._project(organization, "Apollo")
        self._link(project, team)
        task = self._task(organization, project)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])

        self.assertEqual(self._teams()[task.pk], team.pk)

    def test_no_connected_team_stays_null(self):
        organization = self._organization("Acme", "acme")
        project = self._project(organization, "Apollo")
        task = self._task(organization, project)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])

        self.assertIsNone(self._teams()[task.pk])

    def test_two_connected_teams_stay_null(self):
        organization = self._organization("Acme", "acme")
        first = self._team(organization, "Platform")
        second = self._team(organization, "Support")
        project = self._project(organization, "Apollo")
        self._link(project, first)
        self._link(project, second)
        task = self._task(organization, project)

        with self.assertLogs(LOGGER_NAME, level="WARNING"):
            self._migrate([BACKFILL_STATE])

        self.assertIsNone(self._teams()[task.pk])

    def test_cross_organization_team_is_never_assigned(self):
        home = self._organization("Acme", "acme")
        away = self._organization("Other", "other")
        foreign = self._team(away, "Elsewhere")
        project = self._project(home, "Apollo")
        self._link(project, foreign)
        task = self._task(home, project)

        with self.assertLogs(LOGGER_NAME, level="WARNING"):
            self._migrate([BACKFILL_STATE])

        self.assertIsNone(self._teams()[task.pk])

    def test_one_task_can_be_assigned_while_another_is_ambiguous(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        support = self._team(organization, "Support")
        single = self._project(organization, "Single")
        self._link(single, team)
        assigned = self._task(organization, single, "assigned")
        many = self._project(organization, "Many")
        self._link(many, team)
        self._link(many, support)
        ambiguous = self._task(organization, many, "ambiguous")

        with self.assertLogs(LOGGER_NAME, level="WARNING"):
            self._migrate([BACKFILL_STATE])

        teams = self._teams()
        self.assertEqual(teams[assigned.pk], team.pk)
        self.assertIsNone(teams[ambiguous.pk])

    def test_backfill_records_the_rows_it_assigned(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        project = self._project(organization, "Apollo")
        self._link(project, team)
        task = self._task(organization, project)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])

        Log = self._backfilled().get_model("tasks", "TaskTeamBackfillLog")
        entry = Log.objects.get(task_id=task.pk)
        self.assertEqual(entry.team_id, team.pk)

    def test_backfill_is_idempotent(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        project = self._project(organization, "Apollo")
        self._link(project, team)
        task = self._task(organization, project)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])
        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._run("forwards")

        Log = self._backfilled().get_model("tasks", "TaskTeamBackfillLog")
        self.assertEqual(Log.objects.filter(task_id=task.pk).count(), 1)
        self.assertEqual(self._teams()[task.pk], team.pk)

    # -- reverse ------------------------------------------------------------

    def test_reverse_restores_exactly_the_rows_it_changed(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        project = self._project(organization, "Apollo")
        self._link(project, team)
        assigned = self._task(organization, project, "assigned")
        untouched = self._task(organization, project, "untouched")

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])

        other = self._team(organization, "Support")
        Task = self._backfilled().get_model("tasks", "Task")
        Task.objects.filter(pk=untouched.pk).update(team_id=other.pk)

        with self.assertLogs(LOGGER_NAME, level="WARNING"):
            self._run("backwards")

        teams = self._teams()
        self.assertIsNone(teams[assigned.pk])
        self.assertEqual(teams[untouched.pk], other.pk)

    def test_reverse_preserves_a_team_chosen_after_the_backfill(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        replacement = self._team(organization, "Support")
        project = self._project(organization, "Apollo")
        self._link(project, team)
        task = self._task(organization, project)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])

        Task = self._backfilled().get_model("tasks", "Task")
        Task.objects.filter(pk=task.pk).update(team_id=replacement.pk)

        with self.assertLogs(LOGGER_NAME, level="WARNING") as logs:
            self._run("backwards")

        self.assertEqual(self._teams()[task.pk], replacement.pk)
        self.assertTrue(
            any(
                "task_team_backfill_reverse_preserved" in record.getMessage()
                for record in logs.records
            )
        )

    def test_forward_again_after_reverse_is_identical(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        project = self._project(organization, "Apollo")
        self._link(project, team)
        task = self._task(organization, project)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])
        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._run("backwards")
        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._run("forwards")

        self.assertEqual(self._teams()[task.pk], team.pk)

    def test_backfill_does_not_touch_project_team_links(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        project = self._project(organization, "Apollo")
        self._link(project, team)
        self._task(organization, project)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])

        ProjectTeam = self._backfilled().get_model("projects", "ProjectTeam")
        self.assertEqual(
            set(ProjectTeam.objects.values_list("project_id", "team_id")),
            {(project.pk, team.pk)},
        )


class TaskTeamMigrationGraphTests(TestCase):
    def test_backfill_depends_on_its_schema_step(self):
        loader = MigrationLoader(connection)
        migration = loader.disk_migrations[BACKFILL_STATE]

        self.assertIn(SCHEMA_STATE, migration.dependencies)

    def test_migration_graph_is_acyclic(self):
        loader = MigrationLoader(connection)
        loader.build_graph()

        for node in loader.graph.node_map:
            self.assertEqual(loader.graph.forwards_plan(node)[-1], node)

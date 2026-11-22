"""Phase 2 acceptance tests for ``ProjectTeam`` and its backfill.

Database-backed classes run on PostgreSQL: the constraints, the chunked
``RunPython`` and the transaction semantics are all PostgreSQL behaviour.

Migration tests use historical models only, exactly like the migration itself,
and restore the newest graph in ``tearDown`` so the rest of the suite never sees
a partially migrated schema.
"""

from __future__ import annotations

import logging
from importlib import import_module
from types import SimpleNamespace
from unittest import mock

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from apps.organizations.middleware import SESSION_KEY
from apps.projects.models import Project, ProjectTeam
from apps.projects.services import disconnect_team_from_project
from apps.teams.models import Team

from .factories import make_org, make_project, make_user

LOGGER_NAME = "deskflow.migrations.projects"
BACKFILL_MODULE = "apps.projects.migrations.0003_backfill_projectteam"
SCHEMA_STATE = ("projects", "0002_projectteam")
BACKFILL_STATE = ("projects", "0003_backfill_projectteam")
SUMMARY_PREFIX = "projectteam_backfill_done"
WARNING_PREFIX = "projectteam_backfill_cross_organization"


# --- Model -------------------------------------------------------------------


class ProjectTeamModelTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.team = Team.objects.create(
            organization=self.organization, name="Platform", created_by=self.owner
        )
        self.project = make_project(self.organization, self.owner)

    def _link(self, project, team) -> ProjectTeam:
        link = ProjectTeam(project=project, team=team)
        link.full_clean()
        link.save()
        return link

    def test_same_organization_link_is_valid(self):
        link = self._link(self.project, self.team)

        self.assertEqual(link, self.project.team_links.get())
        self.assertEqual(link, self.team.project_links.get())

    def test_clean_rejects_a_cross_organization_link(self):
        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        foreign_team = Team.objects.create(
            organization=other_org, name="Foreign", created_by=other_owner
        )

        link = ProjectTeam(project=self.project, team=foreign_team)

        with self.assertRaises(ValidationError) as caught:
            link.full_clean()
        self.assertIn("team", caught.exception.message_dict)
        self.assertFalse(ProjectTeam.objects.exists())

    def test_duplicate_pair_is_rejected_by_the_unique_constraint(self):
        self._link(self.project, self.team)

        with self.assertRaises(IntegrityError), transaction.atomic():
            ProjectTeam.objects.create(project=self.project, team=self.team)

        self.assertEqual(ProjectTeam.objects.count(), 1)

    def test_several_projects_can_share_one_team(self):
        second = make_project(self.organization, self.owner, name="Apollo")

        self._link(self.project, self.team)
        self._link(second, self.team)

        self.assertEqual(self.team.project_links.count(), 2)

    def test_one_project_can_connect_to_several_teams(self):
        support = Team.objects.create(
            organization=self.organization, name="Support", created_by=self.owner
        )

        self._link(self.project, self.team)
        self._link(self.project, support)

        self.assertEqual(
            set(self.project.team_links.values_list("team_id", flat=True)),
            {self.team.pk, support.pk},
        )


class ProjectTeamMirrorSaveTests(TestCase):
    """`Project.save()` mirrors only a team value it actually persisted.

    The compatibility column is still written by the project form and the API,
    so a save that did not touch it must not mirror an in-memory value the
    database does not hold (migration plan §6.10).
    """

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.team = Team.objects.create(
            organization=self.organization, name="Platform", created_by=self.owner
        )

    def test_an_ordinary_save_mirrors_the_team(self):
        self.project.team = self.team
        self.project.save()

        self.assertTrue(
            ProjectTeam.objects.filter(project=self.project, team=self.team).exists()
        )

    def test_update_fields_including_the_team_mirrors_it(self):
        project = Project.objects.get(pk=self.project.pk)
        project.team = self.team

        project.save(update_fields=["team", "updated_at"])

        self.assertTrue(
            ProjectTeam.objects.filter(project=project, team=self.team).exists()
        )

    def test_update_fields_without_the_team_does_not_mirror_it(self):
        project = Project.objects.get(pk=self.project.pk)
        project.team = self.team

        project.save(update_fields=["name"])

        self.assertFalse(ProjectTeam.objects.exists())
        project.refresh_from_db()
        self.assertIsNone(project.team_id)

    def test_clearing_the_team_leaves_the_links_alone(self):
        self.project.team = self.team
        self.project.save()
        project = Project.objects.get(pk=self.project.pk)
        project.team = None

        project.save(update_fields=["team", "updated_at"])

        project.refresh_from_db()
        self.assertIsNone(project.team_id)
        # Only the explicit association service removes a link.
        self.assertTrue(
            ProjectTeam.objects.filter(project=project, team=self.team).exists()
        )

    def test_a_stale_instance_cannot_resurrect_a_disconnected_link(self):
        self.project.team = self.team
        self.project.save()
        self.assertTrue(
            disconnect_team_from_project(project=self.project, team=self.team)
        )

        stale = Project.objects.get(pk=self.project.pk)
        stale.team = self.team  # in memory only; the column is NULL
        stale.save(update_fields=["name"])

        self.assertFalse(
            ProjectTeam.objects.filter(project=stale, team=self.team).exists()
        )
        self.assertIsNone(Project.objects.get(pk=self.project.pk).team_id)


class ProjectUpdateAtomicityTests(TestCase):
    """The project update and its compatibility mirror are one transaction."""

    def setUp(self):
        self.owner = make_user("atomic-owner@example.com")
        self.organization = make_org("Atomic", self.owner)
        self.team = Team.objects.create(
            organization=self.organization, name="Platform", created_by=self.owner
        )
        self.project = make_project(self.organization, self.owner)
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def payload(self, **overrides):
        data = {
            "name": "Renamed",
            "description": "",
            "status": self.project.status,
            "team": str(self.team.pk),
            "start_date": "",
            "due_date": "",
        }
        data.update(overrides)
        return data

    def test_the_project_and_its_mirror_are_written_together(self):
        response = self.client.post(
            reverse("projects:update", kwargs={"pk": self.project.pk}), self.payload()
        )

        self.assertEqual(response.status_code, 302)
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, "Renamed")
        self.assertEqual(self.project.team_id, self.team.pk)
        self.assertTrue(
            ProjectTeam.objects.filter(project=self.project, team=self.team).exists()
        )

    def test_a_mirror_failure_rolls_the_project_back(self):
        with (
            mock.patch(
                "apps.projects.models.ProjectTeam.objects.get_or_create",
                side_effect=RuntimeError("mirror failed"),
            ),
            self.assertRaises(RuntimeError),
        ):
            self.client.post(
                reverse("projects:update", kwargs={"pk": self.project.pk}),
                self.payload(),
            )

        self.project.refresh_from_db()
        self.assertEqual(self.project.name, "Platform")
        self.assertIsNone(self.project.team_id)


# --- Migration ---------------------------------------------------------------


class ProjectTeamBackfillMigrationTests(TransactionTestCase):
    """Runs ``projects.0003`` against real rows on PostgreSQL.

    ``serialized_rollback`` stays off: this class writes its own fixtures, and
    restoring the suite-wide snapshot after another ``TransactionTestCase``
    has flushed and rebuilt the content types collides on their natural key.
    """

    def setUp(self):
        self._migrate([SCHEMA_STATE])
        self.historical = self._historical(SCHEMA_STATE)
        self.Organization = self.historical.get_model("organizations", "Organization")
        self.Team = self.historical.get_model("teams", "Team")
        self.Project = self.historical.get_model("projects", "Project")

    def tearDown(self):
        # Re-applying the backfill to leftover fixtures is not under test; keep
        # its records out of the captured test output.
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

    def _project(self, organization, name: str, team=None):
        return self.Project.objects.create(
            organization_id=organization.pk,
            name=name,
            team_id=team.pk if team is not None else None,
        )

    def _pairs(self):
        ProjectTeam = self._backfilled().get_model("projects", "ProjectTeam")
        return set(ProjectTeam.objects.values_list("project_id", "team_id"))

    def _run(self, function_name: str):
        """Run the migration function itself, as ``RunPython`` would."""
        module = import_module(BACKFILL_MODULE)
        schema_editor = SimpleNamespace(connection=connection)
        getattr(module, function_name)(self._backfilled(), schema_editor)

    def _summary(self, records):
        return [r for r in records if r.getMessage().startswith(SUMMARY_PREFIX)]

    def _warnings(self, records):
        return [r for r in records if r.getMessage().startswith(WARNING_PREFIX)]

    # -- forward ------------------------------------------------------------

    def test_valid_legacy_pair_creates_exactly_one_link(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        project = self._project(organization, "Apollo", team)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])

        self.assertEqual(self._pairs(), {(project.pk, team.pk)})

    def test_project_without_a_team_gets_no_link(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        linked = self._project(organization, "Apollo", team)
        self._project(organization, "No team", None)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])

        self.assertEqual(self._pairs(), {(linked.pk, team.pk)})

    def test_cross_organization_pair_is_skipped_and_reported(self):
        home = self._organization("Acme", "acme")
        away = self._organization("Other", "other")
        foreign_team = self._team(away, "Elsewhere")
        project = self._project(home, "Apollo", foreign_team)

        with self.assertLogs(LOGGER_NAME, level="WARNING") as logs:
            self._migrate([BACKFILL_STATE])

        self.assertEqual(self._pairs(), set())
        warnings = self._warnings(logs.records)
        self.assertEqual(len(warnings), 1)
        self.assertIn(f"project_id={project.pk}", warnings[0].getMessage())
        self.assertIn(f"team_id={foreign_team.pk}", warnings[0].getMessage())
        self.assertIn(f"project_organization_id={home.pk}", warnings[0].getMessage())

    def test_warning_carries_identifiers_and_no_tenant_data(self):
        home = self._organization("Sensitive Tenant Home", "sensitive-home")
        away = self._organization("Sensitive Tenant Away", "sensitive-away")
        foreign_team = self._team(away, "Secret Squad")
        self._project(home, "Secret Apollo", foreign_team)

        with self.assertLogs(LOGGER_NAME, level="WARNING") as logs:
            self._migrate([BACKFILL_STATE])

        message = self._warnings(logs.records)[0].getMessage()
        self.assertNotIn("Sensitive", message)
        self.assertNotIn("Secret", message)
        self.assertNotIn("sensitive", message.lower())
        self.assertNotIn("secret", message.lower())

    def test_summary_reports_created_and_skipped_counts(self):
        home = self._organization("Acme", "acme")
        away = self._organization("Other", "other")
        team = self._team(home, "Platform")
        self._project(home, "Apollo", team)
        self._project(home, "Borealis", team)
        self._project(home, "Skipped", self._team(away, "Elsewhere"))

        with self.assertLogs(LOGGER_NAME, level="INFO") as logs:
            self._migrate([BACKFILL_STATE])

        summaries = self._summary(logs.records)
        self.assertEqual(len(summaries), 1)
        message = summaries[0].getMessage()
        self.assertIn("created=2", message)
        self.assertIn("skipped=1", message)

    def test_backfill_is_idempotent(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        self._project(organization, "Apollo", team)
        self._project(organization, "Borealis", team)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])
        self.assertEqual(len(self._pairs()), 2)

        with self.assertLogs(LOGGER_NAME, level="INFO") as logs:
            self._run("forwards")

        self.assertEqual(len(self._pairs()), 2)
        self.assertIn("created=0", self._summary(logs.records)[0].getMessage())

    def test_legacy_project_team_values_are_unchanged(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        project = self._project(organization, "Apollo", team)
        self._project(organization, "No team", None)
        before = dict(self.Project.objects.values_list("id", "team_id"))

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])

        after = dict(
            self._backfilled()
            .get_model("projects", "Project")
            .objects.values_list("id", "team_id")
        )
        self.assertEqual(after, before)
        self.assertEqual(after[project.pk], team.pk)

    # -- reverse ------------------------------------------------------------

    def test_reverse_removes_backfilled_links(self):
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        self._project(organization, "Apollo", team)
        self._project(organization, "Borealis", team)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])
        self.assertEqual(len(self._pairs()), 2)

        self._run("backwards")

        self.assertEqual(self._pairs(), set())

    def test_reverse_preserves_unrelated_manual_links(self):
        organization = self._organization("Acme", "acme")
        platform = self._team(organization, "Platform")
        support = self._team(organization, "Support")
        project = self._project(organization, "Apollo", platform)
        unlinked_project = self._project(organization, "No team", None)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])
        ProjectTeam = self._backfilled().get_model("projects", "ProjectTeam")
        ProjectTeam.objects.create(project_id=project.pk, team_id=support.pk)
        ProjectTeam.objects.create(project_id=unlinked_project.pk, team_id=platform.pk)

        self._run("backwards")

        # The legacy pair goes; both manual links stay, including the one on a
        # project the legacy column never described.
        self.assertEqual(
            self._pairs(),
            {(project.pk, support.pk), (unlinked_project.pk, platform.pk)},
        )

    def test_reverse_cannot_distinguish_an_identical_manual_link(self):
        """Documented limitation: an identical manual pair is removed.

        The reverse rule can only compare content, and a manually created
        ``(project, team)`` row that duplicates the legacy pair is the same row
        in every column a comparison can read. Ownership therefore cannot be
        established, and the approved rule removes it. No relationship is lost:
        ``Project.team`` still holds the pair, and re-running the forward
        migration recreates the link. The row's own id and timestamps are the
        only casualty.
        """
        organization = self._organization("Acme", "acme")
        team = self._team(organization, "Platform")
        project = self._project(organization, "Apollo", team)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])
        ProjectTeam = self._backfilled().get_model("projects", "ProjectTeam")
        # Simulate a row created deliberately after the backfill ran.
        ProjectTeam.objects.filter(project_id=project.pk).delete()
        manual = ProjectTeam.objects.create(project_id=project.pk, team_id=team.pk)

        self._run("backwards")

        self.assertFalse(ProjectTeam.objects.filter(pk=manual.pk).exists())
        self.assertEqual(self.Project.objects.get(pk=project.pk).team_id, team.pk)

        # The legacy column still describes the relationship, so the forward
        # migration restores exactly what the reverse removed.
        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._run("forwards")
        self.assertEqual(self._pairs(), {(project.pk, team.pk)})

    def test_reverse_leaves_a_link_whose_legacy_team_changed(self):
        """Documented limitation: no ledger means no ownership after an edit."""
        organization = self._organization("Acme", "acme")
        original = self._team(organization, "Platform")
        replacement = self._team(organization, "Support")
        project = self._project(organization, "Apollo", original)

        with self.assertLogs(LOGGER_NAME, level="INFO"):
            self._migrate([BACKFILL_STATE])
        self.Project.objects.filter(pk=project.pk).update(team_id=replacement.pk)

        self._run("backwards")

        # The backfilled row no longer matches the legacy pair, so it survives.
        self.assertEqual(self._pairs(), {(project.pk, original.pk)})


# --- Migration graph ---------------------------------------------------------


class ProjectTeamMigrationGraphTests(TestCase):
    def test_backfill_depends_on_the_schema_migration(self):
        loader = MigrationLoader(connection)
        migration = loader.disk_migrations[BACKFILL_STATE]

        self.assertEqual(migration.dependencies, [SCHEMA_STATE])

    def test_migration_graph_is_acyclic(self):
        loader = MigrationLoader(connection)
        loader.build_graph()

        # ``forwards_plan`` walks the dependencies; a cycle makes it fail
        # rather than return a plan for every node.
        for node in loader.graph.node_map:
            self.assertEqual(loader.graph.forwards_plan(node)[-1], node)

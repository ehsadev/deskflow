"""UUIDv7 public identifier behaviour.

Public identifiers are additive: integer primary keys and every foreign key stay
in place, so these tests also guard that no relationship was re-keyed.
"""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.core.identifiers import uuid7
from apps.projects.forms import ProjectForm
from apps.projects.models import Project
from apps.teams.models import Team
from tests.factories import make_org, make_project, make_task, make_ticket, make_user


class Uuid7GenerationTests(SimpleTestCase):
    def test_generator_returns_uuid_version_7(self):
        value = uuid7()

        self.assertIsInstance(value, uuid.UUID)
        self.assertEqual(value.version, 7)
        self.assertEqual(value.variant, uuid.RFC_4122)

    def test_timestamp_prefix_encodes_the_current_epoch(self):
        # A few milliseconds of tolerance absorbs clock read granularity.
        before = int(datetime.now(UTC).timestamp() * 1000) - 50
        value = uuid7()
        after = int(datetime.now(UTC).timestamp() * 1000) + 50

        timestamp_ms = value.int >> 80
        self.assertGreaterEqual(timestamp_ms, before)
        self.assertLessEqual(timestamp_ms, after)

    def test_values_are_unique_across_repeated_generation(self):
        values = [uuid7() for _ in range(5000)]

        self.assertEqual(len(set(values)), len(values))

    def test_values_are_unique_across_threads(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            values = list(pool.map(lambda _: uuid7(), range(2000)))

        self.assertEqual(len(set(values)), len(values))


class PublicIdentifierModelTests(TestCase):
    def setUp(self):
        self.owner = make_user("identifiers@example.com")
        self.organization = make_org("Identifiers", self.owner)

    def test_core_entities_receive_distinct_uuid7_identifiers(self):
        team = Team.objects.create(
            organization=self.organization, name="Platform", created_by=self.owner
        )
        project = make_project(self.organization, self.owner)
        task = make_task(self.organization, project, self.owner)
        ticket = make_ticket(self.organization, self.owner)

        values = [
            self.organization.public_id,
            team.public_id,
            project.public_id,
            task.public_id,
            ticket.public_id,
        ]
        for value in values:
            self.assertEqual(value.version, 7)
        self.assertEqual(len(set(values)), len(values))

    def test_public_identifier_is_persisted_and_read_back(self):
        project = make_project(self.organization, self.owner)

        reloaded = Project.objects.get(pk=project.pk)

        self.assertEqual(reloaded.public_id, project.public_id)

    def test_public_identifier_is_unique_in_the_database(self):
        project = make_project(self.organization, self.owner)
        duplicate = Project(
            organization=self.organization,
            name="Duplicate identifier",
            public_id=project.public_id,
        )

        with self.assertRaises(IntegrityError), transaction.atomic():
            duplicate.save()

    def test_integer_primary_keys_and_relations_are_unchanged(self):
        project = make_project(self.organization, self.owner)
        task = make_task(self.organization, project, self.owner)

        self.assertIsInstance(project.pk, int)
        self.assertIsInstance(task.pk, int)
        self.assertEqual(task.project_id, project.pk)
        self.assertEqual(list(project.tasks.values_list("pk", flat=True)), [task.pk])
        self.assertEqual(self.organization.projects.get(pk=project.pk), project)

    def test_public_identifier_is_not_user_editable(self):
        form = ProjectForm(organization=self.organization)

        self.assertNotIn("public_id", form.fields)


class PublicIdentifierApiTests(TestCase):
    def setUp(self):
        self.owner = make_user("identifiers-api@example.com")
        self.organization = make_org("Identifiers API", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.client.force_login(self.owner)

    def test_project_api_exposes_public_id_and_keeps_the_numeric_id(self):
        response = self.client.get(
            reverse(
                "api-v1:project-detail",
                kwargs={
                    "org_slug": self.organization.slug,
                    "pk": self.project.pk,
                },
            )
        )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        # The existing contract is preserved...
        self.assertEqual(data["id"], self.project.pk)
        # ...and the UUIDv7 identifier is available alongside it.
        self.assertEqual(uuid.UUID(data["public_id"]), self.project.public_id)

    def test_list_endpoints_carry_public_identifiers(self):
        make_task(self.organization, self.project, self.owner)
        make_ticket(self.organization, self.owner)

        projects = self.client.get(
            reverse("api-v1:project-list", kwargs={"org_slug": self.organization.slug})
        ).json()["results"]
        teams = self.client.get(
            reverse("api-v1:team-list", kwargs={"org_slug": self.organization.slug})
        ).json()["results"]
        tasks = self.client.get(
            reverse("api-v1:task-list", kwargs={"org_slug": self.organization.slug})
        ).json()["results"]
        tickets = self.client.get(
            reverse("api-v1:ticket-list", kwargs={"org_slug": self.organization.slug})
        ).json()["results"]

        self.assertEqual(uuid.UUID(projects[0]["public_id"]), self.project.public_id)
        self.assertEqual(uuid.UUID(tasks[0]["public_id"]).version, 7)
        self.assertEqual(uuid.UUID(tickets[0]["public_id"]).version, 7)
        self.assertEqual(teams, [])

    def test_a_public_identifier_is_not_an_access_token(self):
        # The identifier changes nothing about authorization: a non-member
        # still cannot read the organization's projects.
        stranger = make_user("identifiers-stranger@example.com")
        self.client.force_login(stranger)

        response = self.client.get(
            reverse(
                "api-v1:project-detail",
                kwargs={
                    "org_slug": self.organization.slug,
                    "pk": self.project.pk,
                },
            )
        )

        self.assertIn(response.status_code, (403, 404))

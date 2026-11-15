"""UUIDv7 primary identifier behaviour."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from django.apps import apps
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.core.identifiers import uuid7
from apps.organizations.middleware import SESSION_KEY
from apps.projects.forms import ProjectForm
from apps.projects.models import Project
from apps.teams.models import Team
from tests.factories import make_org, make_project, make_task, make_ticket, make_user

FIRST_PARTY = {
    "accounts",
    "organizations",
    "teams",
    "projects",
    "tasks",
    "tickets",
    "activity",
    "notifications",
}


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


class PrimaryKeyModelTests(TestCase):
    def setUp(self):
        self.owner = make_user("identifiers@example.com")
        self.organization = make_org("Identifiers", self.owner)

    def test_no_first_party_model_retains_an_integer_primary_key(self):
        for model in apps.get_models():
            if model._meta.app_label not in FIRST_PARTY:
                continue
            with self.subTest(model=model.__name__):
                self.assertEqual(model._meta.pk.__class__.__name__, "UUIDField")
                self.assertTrue(model._meta.pk.primary_key)

    def test_every_created_record_gets_a_version_7_identifier(self):
        team = Team.objects.create(
            organization=self.organization, name="Platform", created_by=self.owner
        )
        project = make_project(self.organization, self.owner)
        task = make_task(self.organization, project, self.owner)
        ticket = make_ticket(self.organization, self.owner)

        identifiers = [
            self.owner.pk,
            self.organization.pk,
            team.pk,
            project.pk,
            task.pk,
            ticket.pk,
        ]
        for value in identifiers:
            self.assertIsInstance(value, uuid.UUID)
            self.assertEqual(value.version, 7)

    def test_identifiers_are_persisted_and_read_back(self):
        project = make_project(self.organization, self.owner)

        reloaded = Project.objects.get(pk=project.pk)

        self.assertEqual(reloaded.pk, project.pk)

    def test_primary_key_is_unique_in_the_database(self):
        project = make_project(self.organization, self.owner)
        duplicate = Project(
            id=project.pk, organization=self.organization, name="Duplicate key"
        )

        with self.assertRaises(IntegrityError), transaction.atomic():
            duplicate.save()

    def test_relations_and_many_to_many_tables_keep_their_values(self):
        project = make_project(self.organization, self.owner)
        task = make_task(self.organization, project, self.owner)
        ticket = make_ticket(self.organization, self.owner)

        self.assertEqual(task.project_id, project.pk)
        self.assertEqual(project.tasks.get(pk=task.pk), task)
        self.assertEqual(ticket.organization_id, self.organization.pk)
        self.assertEqual(
            list(project.members.values_list("pk", flat=True)),
            [],  # no ProjectMembership rows were created here
        )

    def test_project_has_no_separate_public_identifier(self):
        project = make_project(self.organization, self.owner)

        self.assertFalse(hasattr(project, "public_id"))
        self.assertNotIn("public_id", {field.name for field in Project._meta.fields})
        self.assertNotIn(
            "public_id", ProjectForm(organization=self.organization).fields
        )

    def test_user_foreign_keys_resolve(self):
        project = make_project(self.organization, self.owner)

        self.assertEqual(project.created_by.pk, self.owner.pk)
        self.assertEqual(
            self.owner.created_projects.get(pk=project.pk),
            project,
        )


class IdentifierRoutingTests(TestCase):
    def setUp(self):
        self.owner = make_user("identifiers-routes@example.com")
        self.organization = make_org("Identifiers Routes", self.owner)
        self.project = make_project(self.organization, self.owner)
        self.client.force_login(self.owner)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def test_uuid_route_resolves_and_reverses(self):
        url = reverse("projects:detail", args=[self.project.pk])

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.project.name)

    def test_invalid_uuid_path_returns_not_found(self):
        response = self.client.get("/projects/not-a-uuid/")

        self.assertEqual(response.status_code, 404)

    def test_foreign_object_uuid_still_returns_not_found(self):
        other_owner = make_user("identifiers-other@example.com")
        other_org = make_org("Identifiers Other", other_owner)
        foreign = make_project(other_org, other_owner, name="Foreign")
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

        response = self.client.get(reverse("projects:detail", args=[foreign.pk]))

        self.assertEqual(response.status_code, 404)

    def test_api_returns_the_uuid_as_the_identifier(self):
        response = self.client.get(
            reverse(
                "api-v1:project-detail",
                kwargs={"org_slug": self.organization.slug, "pk": self.project.pk},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], str(self.project.pk))
        self.assertNotIn("public_id", response.json())

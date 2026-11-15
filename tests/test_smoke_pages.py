"""Page-rendering smoke tests.

The targeted tests assert behaviour; these assert that every primary template
renders for a realistic user without raising. A broken template is otherwise
only discovered by a human clicking around.
"""

from __future__ import annotations

from django.test import TestCase
from django.urls import reverse

from apps.organizations.middleware import SESSION_KEY
from apps.teams.models import Team

from .factories import make_org, make_project, make_task, make_ticket, make_user


class PageSmokeTests(TestCase):
    def setUp(self):
        self.user = make_user("owner@example.com")
        self.organization = make_org("Acme", self.user)
        self.project = make_project(self.organization, self.user)
        self.task = make_task(self.organization, self.project, self.user)
        self.ticket = make_ticket(self.organization, self.user)
        self.team = Team.objects.create(
            organization=self.organization, name="Platform", created_by=self.user
        )

        self.client.force_login(self.user)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def test_primary_pages_render(self):
        urls = [
            reverse("dashboard:index"),
            reverse("tasks:list"),
            reverse("tasks:detail", kwargs={"pk": self.task.pk}),
            reverse("tasks:create"),
            reverse("tasks:update", kwargs={"pk": self.task.pk}),
            reverse("tickets:list"),
            reverse("tickets:detail", kwargs={"pk": self.ticket.pk}),
            reverse("tickets:create"),
            reverse("tickets:update", kwargs={"pk": self.ticket.pk}),
            reverse("projects:list"),
            reverse("projects:detail", kwargs={"pk": self.project.pk}),
            reverse("projects:create"),
            reverse("projects:update", kwargs={"pk": self.project.pk}),
            reverse("teams:list"),
            reverse("teams:detail", kwargs={"pk": self.team.pk}),
            reverse("teams:create"),
            reverse("organizations:list"),
            reverse("organizations:detail", kwargs={"slug": self.organization.slug}),
            reverse("organizations:create"),
            reverse("notifications:list"),
            reverse("notifications:preferences"),
            reverse("accounts:profile"),
            reverse("core:healthz"),
        ]

        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(
                    response.status_code, 200, f"{url} returned {response.status_code}"
                )

    def test_home_redirects_to_dashboard(self):
        response = self.client.get(reverse("core:home"))
        self.assertRedirects(response, reverse("dashboard:index"))

    def test_login_page_renders_anonymously(self):
        self.client.logout()
        response = self.client.get(reverse("accounts:login"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sign in")

    def test_unknown_page_returns_404(self):
        response = self.client.get("/no-such-page/")
        self.assertEqual(response.status_code, 404)

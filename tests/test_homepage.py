"""Public landing-page routing, content, and entry-point tests."""

from __future__ import annotations

import re
from collections import Counter

from django.test import TestCase
from django.urls import reverse

from .factories import make_org, make_user


class PublicHomepageTests(TestCase):
    def test_anonymous_visitor_gets_the_landing_page(self):
        response = self.client.get(reverse("core:home"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "home.html")
        self.assertContains(response, "The workspace where delivery and support meet.")

    def test_landing_page_has_one_h1_and_unique_ids(self):
        response = self.client.get(reverse("core:home"))
        html = response.content.decode()

        self.assertEqual(html.count("<h1"), 1)
        ids = re.findall(r'id="([^"]+)"', html)
        duplicates = [value for value, count in Counter(ids).items() if count > 1]
        self.assertEqual(duplicates, [])
        self.assertEqual(
            re.findall(r'<section[^>]+id="([^"]+)"', html),
            ["features", "how-it-works", "preview", "security"],
        )

    def test_calls_to_action_use_the_existing_account_routes(self):
        response = self.client.get(reverse("core:home"))

        self.assertContains(response, f'href="{reverse("accounts:login")}"')
        self.assertContains(response, f'href="{reverse("accounts:register")}"')
        self.assertContains(response, f'href="{reverse("accounts:password_reset")}"')

    def test_metadata_is_present(self):
        response = self.client.get(reverse("core:home"))

        self.assertContains(response, "<title>DeskFlow")
        self.assertContains(response, 'name="description"')
        self.assertContains(response, 'property="og:title"')
        self.assertContains(response, 'name="viewport"')

    def test_homepage_does_not_expose_an_account_or_organization(self):
        user = make_user("private-owner@example.com")
        user.full_name = "Private Person"
        user.save(update_fields=["full_name"])
        make_org("Private Workspace", user)

        response = self.client.get(reverse("core:home"))

        self.assertNotContains(response, "private-owner@example.com")
        self.assertNotContains(response, "Private Person")
        self.assertNotContains(response, "Private Workspace")
        self.assertNotContains(response, "Sign out")

    def test_landing_page_works_without_javascript(self):
        response = self.client.get(reverse("core:home"))

        self.assertNotContains(response, "<script")
        self.assertContains(response, '<details class="mobile-nav">')
        self.assertContains(response, "<summary>")

    def test_existing_login_and_registration_pages_still_render(self):
        self.assertEqual(self.client.get(reverse("accounts:login")).status_code, 200)

        response = self.client.get(reverse("accounts:register"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Create your account")
        self.assertContains(response, 'name="email"')


class AuthenticatedHomepageTests(TestCase):
    def test_authenticated_user_is_sent_to_the_dashboard(self):
        user = make_user("member@example.com")
        self.client.force_login(user)

        response = self.client.get(reverse("core:home"))

        # The dashboard itself may forward a user without an organization to
        # onboarding; this test only owns the homepage's routing decision.
        self.assertRedirects(
            response, reverse("dashboard:index"), fetch_redirect_response=False
        )

    def test_unverified_user_keeps_the_existing_onboarding_path(self):
        user = make_user("unverified@example.com", verified=False)
        self.client.force_login(user)

        response = self.client.get(reverse("core:home"))

        self.assertRedirects(
            response, reverse("dashboard:index"), fetch_redirect_response=False
        )

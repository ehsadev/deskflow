"""Web Push tests.

No test contacts a push service. `pywebpush` is replaced through the provider's
`_load_webpush` seam, which is the same lazy import production uses, so the
provider's real control flow (payload building, per-subscription failure
handling, deactivation) is exercised without network access.
"""

from __future__ import annotations

import io
import json
import tempfile
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.notifications.dispatcher import dispatch_due
from apps.notifications.models import (
    Channel,
    DeliveryStatus,
    EventType,
    Notification,
    NotificationDelivery,
    PushSubscription,
)
from apps.notifications.providers.registry import register_provider, reset_providers
from apps.notifications.providers.webpush import WebPushProvider, normalize_subject
from apps.notifications.services import notify

from .factories import make_org, make_user

PUBLIC_KEY = "B" + "Q" * 86
PRIVATE_KEY = "p" * 43
SUBJECT = "mailto:ops@example.com"
ENDPOINT = "https://push.example.com/send/abc123"
SECOND_ENDPOINT = "https://push.example.com/send/def456"

PUSH_SETTINGS = {
    "WEBPUSH_VAPID_PUBLIC_KEY": PUBLIC_KEY,
    "WEBPUSH_VAPID_PRIVATE_KEY": PRIVATE_KEY,
    "WEBPUSH_VAPID_SUBJECT": SUBJECT,
}


class FakeWebPushError(Exception):
    """Stand-in for pywebpush.WebPushException."""

    def __init__(self, status_code=None):
        self.response = (
            type("Response", (), {"status_code": status_code})()
            if status_code is not None
            else None
        )
        super().__init__(f"push rejected ({status_code})")


def build_fake_module(calls, statuses=None):
    """Return a `_load_webpush()` result that records calls."""
    statuses = statuses or {}

    def fake_webpush(**kwargs):
        calls.append(kwargs)
        endpoint = kwargs["subscription_info"]["endpoint"]
        status = statuses.get(endpoint)
        if status is not None:
            raise FakeWebPushError(status)

    return (fake_webpush, FakeWebPushError)


def subscription_payload(endpoint=ENDPOINT, p256dh="BPk" + "a" * 60, auth="a" * 22):
    return {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}


class SubscriptionEndpointTests(TestCase):
    def setUp(self):
        self.user = make_user("owner@example.com")
        self.other = make_user("other@example.com")
        self.subscribe_url = reverse("notifications:push_subscribe")
        self.unsubscribe_url = reverse("notifications:push_unsubscribe")

    def post_json(self, url, data, **extra):
        return self.client.post(
            url,
            data=json.dumps(data),
            content_type="application/json",
            **extra,
        )

    def test_anonymous_cannot_subscribe(self):
        response = self.post_json(self.subscribe_url, subscription_payload())
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])
        self.assertFalse(PushSubscription.objects.exists())

    def test_authenticated_user_subscribes(self):
        self.client.force_login(self.user)
        response = self.post_json(self.subscribe_url, subscription_payload())

        self.assertEqual(response.status_code, 201)
        subscription = PushSubscription.objects.get()
        self.assertEqual(subscription.user, self.user)
        self.assertEqual(subscription.endpoint, ENDPOINT)
        self.assertTrue(subscription.is_active)

    def test_resubscribing_same_endpoint_updates_instead_of_duplicating(self):
        self.client.force_login(self.user)
        self.post_json(self.subscribe_url, subscription_payload())
        response = self.post_json(
            self.subscribe_url, subscription_payload(p256dh="BPk" + "b" * 60)
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(PushSubscription.objects.count(), 1)
        self.assertTrue(PushSubscription.objects.get().p256dh.endswith("b" * 60))

    def test_invalid_payload_is_rejected(self):
        self.client.force_login(self.user)
        for payload in (
            {},
            {"endpoint": ENDPOINT},
            {"endpoint": ENDPOINT, "keys": {}},
            {"endpoint": ENDPOINT, "keys": {"p256dh": "", "auth": ""}},
            {"endpoint": 123, "keys": {"p256dh": "abc", "auth": "abc"}},
        ):
            with self.subTest(payload=payload):
                response = self.post_json(self.subscribe_url, payload)
                self.assertEqual(response.status_code, 400)
        self.assertFalse(PushSubscription.objects.exists())

    def test_non_https_endpoint_is_rejected(self):
        self.client.force_login(self.user)
        for endpoint in (
            "http://push.example.com/send/abc",
            "javascript:alert(1)",
            "https://",
            "ftp://push.example.com/x",
        ):
            with self.subTest(endpoint=endpoint):
                response = self.post_json(
                    self.subscribe_url, subscription_payload(endpoint=endpoint)
                )
                self.assertEqual(response.status_code, 400)
        self.assertFalse(PushSubscription.objects.exists())

    def test_malformed_json_is_rejected(self):
        self.client.force_login(self.user)
        response = self.client.post(
            self.subscribe_url, data="{not json", content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)

    def test_user_cannot_take_over_another_users_subscription(self):
        PushSubscription.objects.create(
            user=self.other,
            endpoint=ENDPOINT,
            p256dh="BPk" + "c" * 60,
            auth="c" * 22,
        )
        self.client.force_login(self.user)
        response = self.post_json(
            self.subscribe_url, subscription_payload(p256dh="BPk" + "d" * 60)
        )

        self.assertEqual(response.status_code, 403)
        subscription = PushSubscription.objects.get()
        self.assertEqual(subscription.user, self.other)
        self.assertTrue(subscription.p256dh.endswith("c" * 60))

    @override_settings(WEBPUSH_MAX_SUBSCRIPTIONS_PER_USER=1)
    def test_subscription_limit_is_enforced(self):
        self.client.force_login(self.user)
        first = self.post_json(self.subscribe_url, subscription_payload())
        self.assertEqual(first.status_code, 201)

        second = self.post_json(
            self.subscribe_url, subscription_payload(endpoint=SECOND_ENDPOINT)
        )
        self.assertEqual(second.status_code, 400)
        self.assertEqual(PushSubscription.objects.count(), 1)

    def test_unsubscribe_deactivates_own_subscription(self):
        PushSubscription.objects.create(
            user=self.user, endpoint=ENDPOINT, p256dh="BPk" + "e" * 60, auth="e" * 22
        )
        self.client.force_login(self.user)
        response = self.post_json(self.unsubscribe_url, {"endpoint": ENDPOINT})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["deactivated"], 1)
        self.assertFalse(PushSubscription.objects.get().is_active)

    def test_unsubscribe_cannot_touch_another_users_subscription(self):
        PushSubscription.objects.create(
            user=self.other, endpoint=ENDPOINT, p256dh="BPk" + "f" * 60, auth="f" * 22
        )
        self.client.force_login(self.user)
        response = self.post_json(self.unsubscribe_url, {"endpoint": ENDPOINT})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["deactivated"], 0)
        self.assertTrue(PushSubscription.objects.get().is_active)

    def test_endpoints_require_post(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.subscribe_url).status_code, 405)
        self.assertEqual(self.client.get(self.unsubscribe_url).status_code, 405)


class ServiceWorkerTests(TestCase):
    def test_service_worker_is_served_from_the_root(self):
        response = self.client.get("/sw.js")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/javascript")
        self.assertEqual(response["Service-Worker-Allowed"], "/")
        self.assertIn("no-store", response["Cache-Control"])

    def test_service_worker_handles_push_and_click(self):
        body = self.client.get("/sw.js").content.decode()

        self.assertIn('addEventListener("push"', body)
        self.assertIn('addEventListener("notificationclick"', body)
        self.assertIn("showNotification", body)
        self.assertIn("openWindow", body)
        # URL sanitising: same-origin only.
        self.assertIn("self.location.origin", body)

    def test_service_worker_contains_no_secrets(self):
        body = self.client.get("/sw.js").content.decode()
        self.assertNotIn("VAPID", body)
        self.assertNotIn("PRIVATE", body)

    def test_push_client_script_is_referenced_and_discoverable(self):
        from django.contrib.staticfiles import finders

        self.assertIsNotNone(finders.find("js/push.js"))
        self.assertIsNotNone(finders.find("js/sw.js"))

        user = make_user("reader@example.com")
        self.client.force_login(user)
        response = self.client.get(reverse("notifications:preferences"))
        self.assertContains(response, "/static/js/push.js")


@override_settings(**PUSH_SETTINGS)
class PreferencesUiTests(TestCase):
    def setUp(self):
        self.user = make_user("ui@example.com")
        self.client.force_login(self.user)

    def test_public_key_is_rendered(self):
        response = self.client.get(reverse("notifications:preferences"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, PUBLIC_KEY)
        self.assertContains(response, 'data-configured="1"')

    def test_private_key_is_never_rendered(self):
        response = self.client.get(reverse("notifications:preferences"))
        body = response.content.decode()

        self.assertNotIn(PRIVATE_KEY, body)
        self.assertNotIn("WEBPUSH_VAPID_PRIVATE_KEY", body)

    def test_subscription_count_is_shown(self):
        PushSubscription.objects.create(
            user=self.user, endpoint=ENDPOINT, p256dh="BPk" + "g" * 60, auth="g" * 22
        )
        response = self.client.get(reverse("notifications:preferences"))
        self.assertContains(response, "1 browser")


class UnconfiguredPreferencesTests(TestCase):
    @override_settings(WEBPUSH_VAPID_PUBLIC_KEY="", WEBPUSH_VAPID_PRIVATE_KEY="")
    def test_page_explains_that_push_is_unconfigured(self):
        user = make_user("no-keys@example.com")
        self.client.force_login(user)
        response = self.client.get(reverse("notifications:preferences"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-configured="0"')
        self.assertContains(response, "generate_vapid_keys")
        self.assertFalse(response.context["webpush_configured"])


@override_settings(**PUSH_SETTINGS)
class WebPushProviderTests(TestCase):
    """Provider behavior with a configured channel.

    The VAPID settings are pinned here because `notify()` only creates a
    Web Push delivery when `channel_available()` reports the channel as
    configured. Without the override these tests silently depend on the
    developer's `.env` and fail in CI, where no VAPID keys exist.
    """

    def setUp(self):
        self.recipient = make_user("recipient@example.com")
        self.actor = make_user("actor@example.com")
        self.organization = make_org("Acme", self.actor)
        self.subscription = PushSubscription.objects.create(
            user=self.recipient,
            endpoint=ENDPOINT,
            p256dh="BPk" + "h" * 60,
            auth="h" * 22,
        )
        self.notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Fix the thing",
            body="A task needs you",
            url="/tasks/1/",
            actor=self.actor,
        )

    def delivery(self):
        return self.notification.deliveries.get(channel=Channel.WEB_PUSH)

    def test_missing_keys_are_skipped(self):
        provider = WebPushProvider(public_key="", private_key="", subject=SUBJECT)
        outcome = provider.send(self.delivery())
        self.assertEqual(outcome.status, DeliveryStatus.SKIPPED)
        self.assertIn("VAPID keys", outcome.detail)

    def test_missing_library_is_skipped(self):
        with mock.patch(
            "apps.notifications.providers.webpush._load_webpush", return_value=None
        ):
            provider = WebPushProvider(
                public_key=PUBLIC_KEY, private_key=PRIVATE_KEY, subject=SUBJECT
            )
            self.assertFalse(provider.is_configured())
            outcome = provider.send(self.delivery())

        self.assertEqual(outcome.status, DeliveryStatus.SKIPPED)
        self.assertIn("pywebpush", outcome.detail)

    def test_invalid_subject_is_skipped(self):
        provider = WebPushProvider(
            public_key=PUBLIC_KEY, private_key=PRIVATE_KEY, subject="ops@example.com"
        )
        outcome = provider.send(self.delivery())
        self.assertEqual(outcome.status, DeliveryStatus.SKIPPED)
        self.assertIn("SUBJECT", outcome.detail)

    def test_no_subscription_is_skipped(self):
        self.subscription.delete()
        calls = []
        with mock.patch(
            "apps.notifications.providers.webpush._load_webpush",
            return_value=build_fake_module(calls),
        ):
            provider = WebPushProvider(
                public_key=PUBLIC_KEY, private_key=PRIVATE_KEY, subject=SUBJECT
            )
            outcome = provider.send(self.delivery())

        self.assertEqual(outcome.status, DeliveryStatus.SKIPPED)
        self.assertEqual(calls, [])

    def test_successful_send_uses_expected_payload(self):
        calls = []
        with mock.patch(
            "apps.notifications.providers.webpush._load_webpush",
            return_value=build_fake_module(calls),
        ):
            provider = WebPushProvider(
                public_key=PUBLIC_KEY, private_key=PRIVATE_KEY, subject=SUBJECT
            )
            outcome = provider.send(self.delivery())

        self.assertEqual(outcome.status, DeliveryStatus.SENT)
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertEqual(call["subscription_info"]["endpoint"], ENDPOINT)
        self.assertEqual(call["subscription_info"]["keys"]["auth"], "h" * 22)
        self.assertEqual(call["vapid_private_key"], PRIVATE_KEY)
        self.assertEqual(call["vapid_claims"], {"sub": SUBJECT})

        payload = json.loads(call["data"])
        self.assertEqual(payload["title"], "Fix the thing")
        self.assertEqual(payload["body"], "A task needs you")
        self.assertEqual(payload["url"], "/tasks/1/")
        self.assertIn("notification_id", payload)
        # The private key must never travel inside the message body.
        self.assertNotIn(PRIVATE_KEY, call["data"])

        self.subscription.refresh_from_db()
        self.assertIsNotNone(self.subscription.last_success_at)

    def test_expired_subscription_is_deactivated(self):
        calls = []
        with mock.patch(
            "apps.notifications.providers.webpush._load_webpush",
            return_value=build_fake_module(calls, {ENDPOINT: 410}),
        ):
            provider = WebPushProvider(
                public_key=PUBLIC_KEY, private_key=PRIVATE_KEY, subject=SUBJECT
            )
            outcome = provider.send(self.delivery())

        self.assertEqual(outcome.status, DeliveryStatus.FAILED)
        self.subscription.refresh_from_db()
        self.assertFalse(self.subscription.is_active)

    def test_one_dead_subscription_does_not_block_the_others(self):
        second = PushSubscription.objects.create(
            user=self.recipient,
            endpoint=SECOND_ENDPOINT,
            p256dh="BPk" + "i" * 60,
            auth="i" * 22,
        )
        calls = []
        with mock.patch(
            "apps.notifications.providers.webpush._load_webpush",
            return_value=build_fake_module(calls, {ENDPOINT: 404}),
        ):
            provider = WebPushProvider(
                public_key=PUBLIC_KEY, private_key=PRIVATE_KEY, subject=SUBJECT
            )
            outcome = provider.send(self.delivery())

        self.assertEqual(outcome.status, DeliveryStatus.SENT)
        self.assertEqual(len(calls), 2)

        self.subscription.refresh_from_db()
        second.refresh_from_db()
        self.assertFalse(self.subscription.is_active)
        self.assertTrue(second.is_active)
        self.assertIsNotNone(second.last_success_at)

    def test_unexpected_exception_is_contained(self):
        def explode(**kwargs):
            raise RuntimeError("boom")

        with mock.patch(
            "apps.notifications.providers.webpush._load_webpush",
            return_value=(explode, FakeWebPushError),
        ):
            provider = WebPushProvider(
                public_key=PUBLIC_KEY, private_key=PRIVATE_KEY, subject=SUBJECT
            )
            outcome = provider.send(self.delivery())

        self.assertEqual(outcome.status, DeliveryStatus.FAILED)
        self.assertIn("RuntimeError", outcome.detail)
        # An unexpected error is transient, so the subscription stays usable.
        self.subscription.refresh_from_db()
        self.assertTrue(self.subscription.is_active)

    def test_error_detail_does_not_leak_the_endpoint(self):
        calls = []
        with mock.patch(
            "apps.notifications.providers.webpush._load_webpush",
            return_value=build_fake_module(calls, {ENDPOINT: 500}),
        ):
            provider = WebPushProvider(
                public_key=PUBLIC_KEY, private_key=PRIVATE_KEY, subject=SUBJECT
            )
            outcome = provider.send(self.delivery())

        self.assertNotIn(urlsplit(ENDPOINT).path, outcome.detail)


@override_settings(**PUSH_SETTINGS)
class DispatcherIntegrationTests(TestCase):
    """End-to-end delivery creation and dispatch for a configured channel."""

    def setUp(self):
        self.actor = make_user("actor@example.com")
        self.recipient = make_user("recipient@example.com")
        self.organization = make_org("Acme", self.actor)

    def tearDown(self):
        reset_providers()

    def test_subscribed_user_gets_a_push_delivery(self):
        PushSubscription.objects.create(
            user=self.recipient,
            endpoint=ENDPOINT,
            p256dh="BPk" + "j" * 60,
            auth="j" * 22,
        )
        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Push me",
            actor=self.actor,
        )
        self.assertTrue(
            notification.deliveries.filter(channel=Channel.WEB_PUSH).exists()
        )

    def test_dispatcher_marks_push_delivery_sent(self):
        subscription = PushSubscription.objects.create(
            user=self.recipient,
            endpoint=ENDPOINT,
            p256dh="BPk" + "k" * 60,
            auth="k" * 22,
        )
        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Dispatch me",
            actor=self.actor,
        )

        calls = []
        with mock.patch(
            "apps.notifications.providers.webpush._load_webpush",
            return_value=build_fake_module(calls),
        ):
            register_provider(
                WebPushProvider(
                    public_key=PUBLIC_KEY, private_key=PRIVATE_KEY, subject=SUBJECT
                )
            )
            report = dispatch_due()

        delivery = notification.deliveries.get(channel=Channel.WEB_PUSH)
        self.assertEqual(delivery.status, DeliveryStatus.SENT)
        # In-app deliveries are marked SENT when the notification is created, so
        # the dispatcher only had the push delivery left to send.
        self.assertEqual(report.sent, 1)
        self.assertEqual(len(calls), 1)
        subscription.refresh_from_db()
        self.assertIsNotNone(subscription.last_success_at)

    def test_dispatcher_skips_push_when_unconfigured(self):
        PushSubscription.objects.create(
            user=self.recipient,
            endpoint=ENDPOINT,
            p256dh="BPk" + "l" * 60,
            auth="l" * 22,
        )
        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Skip me",
            actor=self.actor,
        )
        with override_settings(
            WEBPUSH_VAPID_PUBLIC_KEY="", WEBPUSH_VAPID_PRIVATE_KEY=""
        ):
            dispatch_due()

        delivery = notification.deliveries.get(channel=Channel.WEB_PUSH)
        self.assertEqual(delivery.status, DeliveryStatus.SKIPPED)


class WebPushEligibilityTests(TestCase):
    """Push delivery creation must follow VAPID configuration, not ambient env.

    Regression coverage for the CI failure: with keys absent, no Web Push
    delivery record may be created; with keys present, exactly one must be.
    The settings are pinned in both directions so the result cannot depend on
    a developer's `.env` file or the CI environment.
    """

    def setUp(self):
        self.actor = make_user("actor@example.com")
        self.recipient = make_user("recipient@example.com")
        self.organization = make_org("Acme", self.actor)
        PushSubscription.objects.create(
            user=self.recipient,
            endpoint=ENDPOINT,
            p256dh="BPk" + "m" * 60,
            auth="m" * 22,
        )

    def make_notification(self):
        return notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Eligibility",
            actor=self.actor,
        )

    @override_settings(WEBPUSH_VAPID_PUBLIC_KEY="", WEBPUSH_VAPID_PRIVATE_KEY="")
    def test_unconfigured_keys_produce_no_push_delivery(self):
        notification = self.make_notification()

        self.assertFalse(
            notification.deliveries.filter(channel=Channel.WEB_PUSH).exists()
        )
        self.assertTrue(notification.deliveries.filter(channel=Channel.IN_APP).exists())

    @override_settings(**PUSH_SETTINGS)
    def test_configured_keys_produce_one_push_delivery(self):
        notification = self.make_notification()

        deliveries = notification.deliveries.filter(channel=Channel.WEB_PUSH)
        self.assertEqual(deliveries.count(), 1)


class VapidKeyCommandTests(TestCase):
    def test_keys_are_generated_and_written_to_an_env_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("DJANGO_DEBUG=True\n", encoding="utf-8")
            stdout = io.StringIO()

            call_command(
                "generate_vapid_keys", "--write-env", str(env_path), stdout=stdout
            )

            written = env_path.read_text(encoding="utf-8")
            self.assertIn("DJANGO_DEBUG=True", written)
            self.assertIn("WEBPUSH_VAPID_PUBLIC_KEY=", written)
            self.assertIn("WEBPUSH_VAPID_SUBJECT=mailto:admin@example.com", written)

            values = dict(
                line.split("=", 1)
                for line in written.splitlines()
                if line.startswith("WEBPUSH_")
            )
            self.assertEqual(len(values["WEBPUSH_VAPID_PRIVATE_KEY"]), 43)
            self.assertEqual(len(values["WEBPUSH_VAPID_PUBLIC_KEY"]), 87)

            # The private key must not be echoed to the console.
            self.assertNotIn(values["WEBPUSH_VAPID_PRIVATE_KEY"], stdout.getvalue())
            self.assertIn(values["WEBPUSH_VAPID_PUBLIC_KEY"], stdout.getvalue())

    def test_rewriting_replaces_existing_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "WEBPUSH_VAPID_PRIVATE_KEY=stale\nOTHER=1\n", encoding="utf-8"
            )

            call_command(
                "generate_vapid_keys",
                "--write-env",
                str(env_path),
                stdout=io.StringIO(),
            )

            written = env_path.read_text(encoding="utf-8")
            self.assertNotIn("stale", written)
            self.assertIn("OTHER=1", written)
            self.assertEqual(written.count("WEBPUSH_VAPID_PRIVATE_KEY="), 1)

    def test_invalid_subject_is_refused(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            call_command(
                "generate_vapid_keys",
                "--subject",
                "admin@example.com",
                stdout=io.StringIO(),
            )

    def test_http_subject_is_refused(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            call_command(
                "generate_vapid_keys",
                "--subject",
                "http://deskflow.example.com",
                stdout=io.StringIO(),
            )


class VapidSubjectTests(TestCase):
    """RFC 8292 restricts the VAPID `sub` claim to `mailto:` and `https:` URIs."""

    def test_mailto_uri_is_accepted(self):
        self.assertEqual(
            normalize_subject("mailto:ops@example.com"), "mailto:ops@example.com"
        )

    def test_https_uri_is_accepted(self):
        self.assertEqual(
            normalize_subject("https://deskflow.example.com/contact"),
            "https://deskflow.example.com/contact",
        )

    def test_surrounding_whitespace_is_ignored(self):
        self.assertEqual(
            normalize_subject("  mailto:ops@example.com "), "mailto:ops@example.com"
        )

    def test_http_uri_is_rejected(self):
        # `http:` parses as a URL but is not a permitted VAPID contact URI.
        self.assertEqual(normalize_subject("http://deskflow.example.com"), "")

    def test_bare_email_is_rejected(self):
        self.assertEqual(normalize_subject("ops@example.com"), "")

    def test_empty_and_malformed_values_are_rejected(self):
        for value in (
            None,
            "",
            "   ",
            "mailto:",
            "mailto:ops",
            "mailto:ops@example.com?subject=x",
            "https://",
            "https:/deskflow.example.com",
            "ftp://example.com",
            "deskflow.example.com",
        ):
            with self.subTest(value=value):
                self.assertEqual(normalize_subject(value), "")

    def test_provider_with_http_subject_is_unconfigured(self):
        with mock.patch(
            "apps.notifications.providers.webpush._load_webpush",
            return_value=build_fake_module([]),
        ):
            provider = WebPushProvider(
                public_key=PUBLIC_KEY,
                private_key=PRIVATE_KEY,
                subject="http://deskflow.example.com",
            )

        self.assertFalse(provider.is_configured())
        outcome = provider.send(
            NotificationDelivery(
                notification=Notification(
                    title="x", recipient_id=1, event_type="task.assigned"
                )
            )
        )
        self.assertEqual(outcome.status, DeliveryStatus.SKIPPED)

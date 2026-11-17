from __future__ import annotations

from unittest import mock
from urllib.error import URLError

from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.notifications.dispatcher import dispatch_due
from apps.notifications.models import (
    Channel,
    DeliveryStatus,
    EventType,
    Notification,
    NotificationDelivery,
    NotificationPreference,
    TelegramLink,
    WhatsAppLink,
)
from apps.notifications.providers.base import DeliveryOutcome
from apps.notifications.providers.http import post_json
from apps.notifications.providers.registry import register_provider, reset_providers
from apps.notifications.providers.whatsapp import MetaCloudAdapter, WhatsAppProvider
from apps.notifications.services import notify

from .factories import add_member, make_org, make_project, make_task, make_user


class FakeProvider:
    """Provider double that records calls and returns a scripted outcome."""

    channel = Channel.TELEGRAM

    def __init__(self, outcome: DeliveryOutcome):
        self.outcome = outcome
        self.calls = 0

    def is_configured(self) -> bool:
        return True

    def send(self, delivery):
        self.calls += 1
        return self.outcome


class HttpTransportLoggingTests(SimpleTestCase):
    def test_transport_failure_never_logs_the_provider_url_or_token(self):
        url = "https://api.telegram.org/bot123456:SECRET-TOKEN/sendMessage"

        with (
            mock.patch("urllib.request.urlopen", side_effect=URLError("offline")),
            self.assertLogs("apps.notifications.http", level="WARNING") as logs,
        ):
            ok, _detail = post_json(url, {"chat_id": "1"}, timeout=1)

        self.assertFalse(ok)
        output = "\n".join(logs.output)
        self.assertIn("api.telegram.org", output)
        self.assertNotIn("SECRET-TOKEN", output)
        self.assertNotIn("123456", output)


class WhatsAppProviderTests(TestCase):
    def setUp(self):
        self.user = make_user("whatsapp@example.com")
        self.organization = make_org("Acme", self.user)
        WhatsAppLink.objects.create(
            user=self.user,
            phone_number="+15550001111",
            is_verified=True,
            opted_in_at=timezone.now(),
        )
        self.notification = Notification.objects.create(
            recipient=self.user,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Task assigned",
            body="Fix the thing",
        )
        self.delivery = NotificationDelivery.objects.create(
            notification=self.notification, channel=Channel.WHATSAPP
        )

    def test_send_uses_a_bearer_header_and_never_puts_the_token_in_the_url(self):
        calls = []

        def transport(url, payload, timeout, headers=None):
            calls.append((url, payload, timeout, headers))
            return True, "200 ok"

        provider = WhatsAppProvider(
            adapter=MetaCloudAdapter(
                phone_number_id="phone-123",
                access_token="secret-whatsapp-token",
                template_name="deskflow_notification",
                transport=transport,
            )
        )

        outcome = provider.send(self.delivery)

        self.assertEqual(outcome.status, DeliveryStatus.SENT)
        url, _payload, _timeout, headers = calls[0]
        self.assertIn("/phone-123/messages", url)
        self.assertNotIn("secret-whatsapp-token", url)
        self.assertEqual(headers["Authorization"], "Bearer secret-whatsapp-token")

    def test_missing_credentials_skip_without_a_request(self):
        calls = []
        provider = WhatsAppProvider(
            adapter=MetaCloudAdapter(
                phone_number_id="",
                access_token="",
                transport=lambda *args, **kwargs: calls.append(args) or (True, "ok"),
            )
        )

        outcome = provider.send(self.delivery)

        self.assertEqual(outcome.status, DeliveryStatus.SKIPPED)
        self.assertEqual(calls, [])


class NotificationCreationTests(TestCase):
    def setUp(self):
        self.actor = make_user("actor@example.com")
        self.recipient = make_user("recipient@example.com")
        self.organization = make_org("Acme", self.actor)

    def test_in_app_delivery_is_created_and_sent(self):
        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Hello",
            actor=self.actor,
        )
        self.assertIsNotNone(notification)

        delivery = NotificationDelivery.objects.get(notification=notification)
        self.assertEqual(delivery.channel, Channel.IN_APP)
        self.assertEqual(delivery.status, DeliveryStatus.SENT)
        self.assertIsNotNone(delivery.sent_at)

    def test_actor_is_not_notified_about_their_own_action(self):
        result = notify(
            recipient=self.actor,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Self",
            actor=self.actor,
        )
        self.assertIsNone(result)
        self.assertFalse(Notification.objects.exists())

    def test_inactive_recipient_is_skipped(self):
        self.recipient.is_active = False
        self.recipient.save(update_fields=["is_active"])
        result = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_COMMENTED,
            title="Nope",
            actor=self.actor,
        )
        self.assertIsNone(result)

    def test_task_assignment_notifies_assignee(self):
        project = make_project(self.organization, self.actor)
        assignee = make_user("assignee@example.com")
        add_member(self.organization, assignee)

        make_task(self.organization, project, self.actor, assignee=assignee)

        notification = Notification.objects.get(recipient=assignee)
        self.assertEqual(notification.event_type, EventType.TASK_ASSIGNED)
        self.assertIn("Fix the thing", notification.title)

    def test_delivery_is_unique_per_channel(self):
        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Hello",
            actor=self.actor,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                NotificationDelivery.objects.create(
                    notification=notification, channel=Channel.IN_APP
                )


# Channel resolution is now gated on operator configuration as well as a
# verified destination, so these tests enable Telegram explicitly.
TELEGRAM_CONFIGURED = dict(
    TELEGRAM_ENABLED=True,
    TELEGRAM_BOT_TOKEN="123456:TEST-TOKEN",
    TELEGRAM_BOT_USERNAME="deskflow_test_bot",
    TELEGRAM_WEBHOOK_SECRET="test-webhook-secret",
)


@override_settings(**TELEGRAM_CONFIGURED)
class ChannelResolutionTests(TestCase):
    def setUp(self):
        self.actor = make_user("actor@example.com")
        self.recipient = make_user("recipient@example.com")
        self.organization = make_org("Acme", self.actor)

    def test_telegram_channel_used_only_when_link_verified(self):
        TelegramLink.objects.create(
            user=self.recipient, chat_id="12345", is_verified=False
        )
        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Unverified",
            actor=self.actor,
        )
        self.assertEqual(notification.deliveries.count(), 1)

        link = TelegramLink.objects.get(user=self.recipient)
        link.is_verified = True
        link.save(update_fields=["is_verified"])

        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Verified",
            actor=self.actor,
        )
        self.assertEqual(notification.deliveries.count(), 2)
        self.assertTrue(
            notification.deliveries.filter(channel=Channel.TELEGRAM).exists()
        )

    def test_disabled_preference_removes_channel(self):
        TelegramLink.objects.create(
            user=self.recipient, chat_id="12345", is_verified=True
        )
        NotificationPreference.objects.create(
            user=self.recipient,
            channel=Channel.TELEGRAM,
            event_type=EventType.TASK_ASSIGNED,
            is_enabled=False,
        )

        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Muted on telegram",
            actor=self.actor,
        )
        self.assertFalse(
            notification.deliveries.filter(channel=Channel.TELEGRAM).exists()
        )


@override_settings(**TELEGRAM_CONFIGURED)
class DispatcherTests(TestCase):
    def setUp(self):
        self.actor = make_user("actor@example.com")
        self.recipient = make_user("recipient@example.com")
        self.organization = make_org("Acme", self.actor)
        TelegramLink.objects.create(
            user=self.recipient, chat_id="999", is_verified=True
        )
        self.notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Dispatch me",
            actor=self.actor,
        )
        self.delivery = self.notification.deliveries.get(channel=Channel.TELEGRAM)

    def tearDown(self):
        reset_providers()

    def test_unconfigured_provider_marks_delivery_skipped(self):
        # Real Telegram provider, but no token in settings, so no request is
        # attempted at all (the channel was configured to create the delivery).
        with override_settings(TELEGRAM_BOT_TOKEN=""):
            report = dispatch_due()
        self.delivery.refresh_from_db()

        self.assertEqual(self.delivery.status, DeliveryStatus.SKIPPED)
        self.assertEqual(report.skipped, 1)

    def test_successful_send_marks_delivery_sent(self):
        provider = FakeProvider(DeliveryOutcome.sent("ok"))
        register_provider(provider)

        report = dispatch_due()
        self.delivery.refresh_from_db()

        self.assertEqual(provider.calls, 1)
        self.assertEqual(self.delivery.status, DeliveryStatus.SENT)
        self.assertIsNotNone(self.delivery.sent_at)
        self.assertEqual(report.sent, 1)

    def test_transient_failure_schedules_a_retry(self):
        provider = FakeProvider(DeliveryOutcome.failed("network is down"))
        register_provider(provider)

        report = dispatch_due()
        self.delivery.refresh_from_db()

        self.assertEqual(self.delivery.status, DeliveryStatus.PENDING)
        self.assertEqual(self.delivery.attempts, 1)
        self.assertGreater(self.delivery.next_attempt_at, timezone.now())
        self.assertEqual(report.retry_scheduled, 1)

    def test_exhausted_retries_end_as_failed(self):
        provider = FakeProvider(DeliveryOutcome.failed("still down"))
        register_provider(provider)

        self.delivery.max_attempts = 2
        self.delivery.save(update_fields=["max_attempts"])

        dispatch_due()
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.status, DeliveryStatus.PENDING)

        self.delivery.next_attempt_at = timezone.now()
        self.delivery.save(update_fields=["next_attempt_at"])

        report = dispatch_due()
        self.delivery.refresh_from_db()

        self.assertEqual(self.delivery.status, DeliveryStatus.FAILED)
        self.assertEqual(self.delivery.attempts, 2)
        self.assertEqual(report.failed, 1)

    def test_permanent_failure_is_not_retried(self):
        provider = FakeProvider(
            DeliveryOutcome.failed("blocked by recipient", retryable=False)
        )
        register_provider(provider)

        dispatch_due()
        self.delivery.refresh_from_db()

        self.assertEqual(self.delivery.status, DeliveryStatus.FAILED)

    def test_sent_deliveries_are_not_dispatched_again(self):
        provider = FakeProvider(DeliveryOutcome.sent("ok"))
        register_provider(provider)

        dispatch_due()
        dispatch_due()

        self.assertEqual(provider.calls, 1)

    def test_dispatch_never_raises_when_provider_explodes(self):
        class ExplodingProvider(FakeProvider):
            def send(self, delivery):
                raise RuntimeError("unexpected")

        register_provider(ExplodingProvider(DeliveryOutcome.sent()))
        report = dispatch_due()

        self.assertEqual(report.processed, 1)
        self.assertTrue(report.errors)


class NotificationAccessTests(TestCase):
    def setUp(self):
        self.actor = make_user("actor@example.com")
        self.recipient = make_user("recipient@example.com")
        self.intruder = make_user("intruder@example.com")
        self.organization = make_org("Acme", self.actor)
        self.notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Private",
            actor=self.actor,
        )

    def test_recipient_can_list_notifications(self):
        self.client.force_login(self.recipient)
        from django.urls import reverse

        response = self.client.get(reverse("notifications:list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["notifications"]), 1)

    def test_notification_in_another_organization_switches_context(self):
        """A push about workspace B must not 404 just because A is active."""
        from django.urls import reverse

        from apps.organizations.middleware import SESSION_KEY
        from apps.organizations.roles import Role

        other_owner = make_user("other-owner@example.com")
        other_organization = make_org("Zulu", other_owner)
        add_member(other_organization, self.recipient, role=Role.MEMBER)
        project = make_project(other_organization, other_owner)
        task = make_task(other_organization, project, other_owner, title="Elsewhere")
        notification = notify(
            recipient=self.recipient,
            organization=other_organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Elsewhere assigned",
            url=reverse("tasks:detail", kwargs={"pk": task.pk}),
            actor=other_owner,
        )

        self.client.force_login(self.recipient)
        # Work in Acme while the notification belongs to Zulu.
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

        response = self.client.get(
            reverse("notifications:open", kwargs={"pk": notification.pk})
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            reverse("tasks:detail", kwargs={"pk": task.pk}),
        )
        self.assertEqual(self.client.session[SESSION_KEY], str(other_organization.pk))
        detail = self.client.get(response["Location"])
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.context["task"], task)

    def test_notification_in_the_active_organization_keeps_the_context(self):
        from django.urls import reverse

        from apps.organizations.middleware import SESSION_KEY

        add_member(self.organization, self.recipient)
        project = make_project(self.organization, self.actor)
        task = make_task(self.organization, project, self.actor, title="Local")
        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Local assignment",
            url=reverse("tasks:detail", kwargs={"pk": task.pk}),
            actor=self.actor,
        )

        self.client.force_login(self.recipient)
        response = self.client.get(
            reverse("notifications:open", kwargs={"pk": notification.pk})
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            reverse("tasks:detail", kwargs={"pk": task.pk}),
        )
        self.assertEqual(self.client.session[SESSION_KEY], str(self.organization.pk))
        self.assertEqual(self.client.get(response["Location"]).status_code, 200)

    def test_revoked_membership_does_not_follow_the_target(self):
        from django.urls import reverse

        from apps.organizations.models import Membership

        project = make_project(self.organization, self.actor)
        task = make_task(self.organization, project, self.actor, title="Gone")
        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Removed assignment",
            url=reverse("tasks:detail", kwargs={"pk": task.pk}),
            actor=self.actor,
        )
        Membership.objects.filter(
            organization=self.organization, user=self.recipient
        ).delete()

        self.client.force_login(self.recipient)
        response = self.client.get(
            reverse("notifications:open", kwargs={"pk": notification.pk})
        )

        self.assertRedirects(response, reverse("notifications:list"))
        detail = self.client.get(reverse("tasks:detail", kwargs={"pk": task.pk}))
        # Without an active membership the organization guard sends the
        # request away instead of rendering the task.
        self.assertIn(detail.status_code, (302, 403, 404))
        self.assertNotContains(detail, "Gone", status_code=detail.status_code)

    def test_unsafe_target_url_falls_back_to_the_inbox(self):
        from django.urls import reverse

        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Phishing",
            url="https://evil.example/steal",
            actor=self.actor,
        )
        add_member(self.organization, self.recipient)

        self.client.force_login(self.recipient)
        response = self.client.get(
            reverse("notifications:open", kwargs={"pk": notification.pk})
        )

        self.assertRedirects(response, reverse("notifications:list"))

    def test_protocol_relative_target_url_is_rejected(self):
        from django.urls import reverse

        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Phishing",
            url="//evil.example/steal",
            actor=self.actor,
        )
        add_member(self.organization, self.recipient)

        self.client.force_login(self.recipient)
        response = self.client.get(
            reverse("notifications:open", kwargs={"pk": notification.pk})
        )

        self.assertRedirects(response, reverse("notifications:list"))

    def test_stale_target_is_reached_but_stays_tenant_scoped(self):
        from django.urls import reverse

        add_member(self.organization, self.recipient)
        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Stale",
            url=reverse(
                "tasks:detail", kwargs={"pk": "00000000-0000-0000-0000-000000000000"}
            ),
            actor=self.actor,
        )

        self.client.force_login(self.recipient)
        response = self.client.get(
            reverse("notifications:open", kwargs={"pk": notification.pk})
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get(response["Location"]).status_code, 404)

    def test_missing_url_returns_to_the_inbox(self):
        from django.urls import reverse

        add_member(self.organization, self.recipient)
        notification = notify(
            recipient=self.recipient,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="No target",
            actor=self.actor,
        )

        self.client.force_login(self.recipient)
        response = self.client.get(
            reverse("notifications:open", kwargs={"pk": notification.pk})
        )

        self.assertRedirects(response, reverse("notifications:list"))

    def test_intruder_cannot_open_someone_elses_notification(self):
        self.client.force_login(self.intruder)
        from django.urls import reverse

        response = self.client.get(
            reverse("notifications:open", kwargs={"pk": self.notification.pk})
        )
        self.assertEqual(response.status_code, 404)

    def test_mark_all_read_only_touches_own_notifications(self):
        other = notify(
            recipient=self.intruder,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Not yours",
            actor=self.actor,
        )
        self.client.force_login(self.recipient)
        from django.urls import reverse

        self.client.post(reverse("notifications:mark_all_read"))

        self.notification.refresh_from_db()
        other.refresh_from_db()
        self.assertTrue(self.notification.is_read)
        self.assertFalse(other.is_read)

    def test_preferences_view_saves_and_disables(self):
        from django.urls import reverse

        self.client.force_login(self.recipient)
        key = f"pref:{Channel.IN_APP}:{EventType.TASK_ASSIGNED}"
        response = self.client.post(
            reverse("notifications:preferences"),
            {key: "on"},
        )
        self.assertEqual(response.status_code, 302)

        self.assertTrue(
            NotificationPreference.objects.get(
                user=self.recipient,
                channel=Channel.IN_APP,
                event_type=EventType.TASK_ASSIGNED,
            ).is_enabled
        )
        self.assertFalse(
            NotificationPreference.objects.get(
                user=self.recipient,
                channel=Channel.IN_APP,
                event_type=EventType.TASK_COMMENTED,
            ).is_enabled
        )

# Notifications

## Design in one paragraph

Business code writes a **Notification** row and one **NotificationDelivery** row
per eligible channel inside its own transaction. It performs no network I/O.
A separate **dispatcher** later reads due deliveries and calls a **provider**.
Each attempt is persisted with its status, attempt count, error text, and next
attempt time. A provider that is not configured marks the delivery `SKIPPED`
instead of failing forever, so an offline or unconfigured deployment stays quiet
and observable.

That is a transactional outbox scoped to notifications. It was chosen over Celery
+ Redis because the requirement is durability, retry, and visibility — not
distributed fan-out. See `DECISIONS/ADR-0006-notification-delivery.md`.

## Models

| Model | Purpose |
|---|---|
| `Notification` | The message: recipient, actor, organization, event type, title, body, url, read state, optional task/ticket |
| `NotificationDelivery` | One row per (notification, channel): status, attempts, max_attempts, last_error, next_attempt_at, sent_at |
| `NotificationPreference` | Explicit per-user opt-out; absence means enabled |
| `PushSubscription` | Browser endpoint + keys; `is_active` toggled off on 404/410 |
| `TelegramLink` | 1:1 chat id, `is_verified` only after the user starts the bot |
| `WhatsAppLink` | 1:1 phone number, verification + recorded opt-in |

Idempotency comes from `unique_delivery_per_notification_channel`.

## Channels

| Channel | Status | Requirement to deliver |
|---|---|---|
| In-app | `TESTED` | Always available; the notification row is the message |
| Web Push | `IMPLEMENTED`, not activated | VAPID keys **and** `pywebpush` installed |
| Telegram | `IMPLEMENTED`, not activated | `TELEGRAM_BOT_TOKEN` + verified link |
| WhatsApp | `IMPLEMENTED`, not activated | Phone number id, access token, approved template, verified opt-in |

## Event types

`task.assigned`, `task.status_changed`, `task.commented`, `ticket.created`,
`ticket.assigned`, `ticket.commented`, `ticket.status_changed`,
`membership.changed`.

The actor is never notified about their own action. Inactive users receive
nothing.

## Preferences

`target_channels(user, event_type)` returns `[in_app]` plus every external
channel where the user has a verified destination **and** has not disabled that
event type. Preferences are edited at `/notifications/preferences/`, which
renders an event × channel matrix and upserts all combinations in one
`bulk_create(update_conflicts=True)`.

## Dispatcher

```bash
python manage.py dispatch_notifications            # up to NOTIFICATION_DISPATCH_BATCH_SIZE
python manage.py dispatch_notifications --limit 10
```

- Selects deliveries with `status=pending AND next_attempt_at <= now`.
- Locks each row with `select_for_update` so two concurrent runs cannot send the
  same message twice.
- One delivery failing never aborts the batch; errors are reported at the end.
- Retry policy: `attempts += 1`, delay `min(30 · 2^(attempts-1), 3600)` seconds,
  `FAILED` once `attempts >= max_attempts` (`NOTIFICATION_MAX_ATTEMPTS`, default 5).
- A non-retryable outcome (e.g. Telegram 403 "bot blocked", invalid WhatsApp
  recipient) becomes `FAILED` immediately.

Schedule it however the deployment prefers — cron, a systemd timer, or a
supervisor loop. There is no built-in scheduler, and none is pretended.

## Provider contract

```python
class NotificationProvider(Protocol):
    channel: str

    def is_configured(self) -> bool: ...
    def send(self, delivery: NotificationDelivery) -> DeliveryOutcome: ...
```

`DeliveryOutcome` is `sent()`, `skipped(detail)`, or
`failed(detail, retryable=…)`. Providers must not raise for expected failures;
they return an outcome. The dispatcher still wraps each attempt in a try/except
and records unexpected exceptions on the report rather than losing the batch.

Registry: `providers/registry.py` (`get_provider`, `register_provider`,
`reset_providers`). Tests register fakes here instead of patching HTTP.

### Telegram
`POST https://api.telegram.org/bot<token>/sendMessage` with the notification
title, body, and an absolute link built from `SITE_BASE_URL`.

### WhatsApp
`POST https://graph.facebook.com/v21.0/<phone_number_id>/messages` using a
**template** (`WHATSAPP_TEMPLATE_NAME`, default `deskflow_notification`) with two
body parameters. Business-initiated messages cannot be free-form; this is a
platform rule, not an implementation shortcut. Requires a Meta business account
and an approved template.

### Web Push
Uses `pywebpush` if installed, VAPID keys from the environment, and the user's
active subscriptions. 404/410 deactivates the subscription. Without the library
or keys, `is_configured()` is false and deliveries are `SKIPPED`.

To activate:

```bash
pip install pywebpush      # then pin it in requirements/base.txt
# generate VAPID keys, set WEBPUSH_VAPID_PUBLIC_KEY / _PRIVATE_KEY / _SUBJECT
```

Browser registration endpoint: `POST /notifications/push/subscribe/` with
`{"endpoint": "...", "keys": {"p256dh": "...", "auth": "..."}}`. The service
worker and client-side subscription script are **not** included yet.

## Offline behaviour

With no network and no credentials:

- Business operations succeed; notifications are written.
- In-app delivery is `SENT`.
- External deliveries are created only for users with a verified destination,
  and then become `SKIPPED` (`provider is not configured`) when dispatched.
- Nothing is lost: the rows remain for inspection, and marking the provider
  configured later allows a retry by resetting `status`/`next_attempt_at`.

## Tests

`tests/test_notifications.py` covers: in-app creation, self-notification
suppression, inactive recipients, task-assignment notifications, per-channel
uniqueness, channel resolution with verified/unverified links, preference
opt-out, `SKIPPED` for unconfigured providers, success, transient retry with
backoff, exhaustion to `FAILED`, non-retryable failure, no duplicate sends,
provider exceptions not aborting the batch, and recipient scoping of the UI.

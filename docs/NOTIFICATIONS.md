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
| Web Push | `COMPLETED` (automated) | VAPID keys **and** `pywebpush` installed, plus an active browser subscription |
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
body parameters and `Authorization: Bearer <access token>`. The token is a
header, never part of the URL, so transport logs cannot capture it.
Business-initiated messages cannot be free-form; this is a platform rule, not an
implementation shortcut. Requires a Meta business account and an approved
template. Live delivery is unverified.

### Web Push

Implements the browser Web Push protocol end to end on the server side, plus the
browser half (service worker + client script) that was previously missing.

**Payload** — `WebPushProvider._payload()` sends JSON:

```json
{ "title": "…", "body": "…", "url": "/tasks/12/", "notification_id": 42 }
```

Title and body are truncated, and the payload is re-trimmed if it would exceed
3 KiB, because push services reject oversized messages with a permanent 413.

**Provider behaviour**

- `is_configured()` is false when the key pair, a valid subject (`mailto:` or
  `https:`), or `pywebpush` is missing → the dispatcher records `SKIPPED`.
- Every active subscription for the recipient is attempted independently. A
  failure on one endpoint does not stop the others.
- HTTP 404/410 marks that subscription `is_active=False`; it is not retried.
  Other failures leave it active so a transient outage can recover.
- A successful send stamps `last_success_at`.
- Error text records the subscription id and HTTP status only — never the
  endpoint (a capability URL) or the push service's response body.

**Endpoints**

| Endpoint | Body | Result |
|---|---|---|
| `POST /notifications/push/subscribe/` | `{"endpoint": "https://…", "keys": {"p256dh": "…", "auth": "…"}}` | `201` created, `200` updated |
| `POST /notifications/push/unsubscribe/` | `{"endpoint": "https://…"}` (JSON, or `endpoint` form field) | `{"deactivated": 0|1}` |

Both require authentication and a POST. Validation: endpoint must be `https`
with a host and ≤ 500 characters; keys must be base64url; a payload of the wrong
shape returns `400`. An endpoint already owned by another account returns `403`
rather than being reassigned, and a user is limited to
`WEBPUSH_MAX_SUBSCRIPTIONS_PER_USER` (default 10) active subscriptions.

**Service worker** — `static/js/sw.js`, served at `/sw.js` by
`apps.notifications.views.service_worker`.

A service worker's scope is bounded by its own URL, so it cannot live under
`/static/` and still control pages. The view serves the file from the static
directory with `Service-Worker-Allowed: /` and `Cache-Control: no-store`, which
keeps one source of truth and avoids a build step.

- `push` → parses JSON, falls back to plain text, then to a default message;
  shows a notification tagged `deskflow-<notification_id>`.
- `notificationclick` → focuses an existing same-origin window and navigates it,
  otherwise opens one.
- `safeUrl()` reduces every URL to a same-origin path; absolute, scheme-relative,
  `javascript:` and `data:` values fall back to `/notifications/`.

**Browser client** — `static/js/push.js`, loaded on the preferences page.

Registers the worker, reports capability and permission state, requests
permission **only** on an explicit click, converts the VAPID public key from
base64url to `applicationServerKey`, creates the `PushSubscription`, and POSTs
it with `X-CSRFToken`. Disabling POSTs the endpoint and then calls
`subscription.unsubscribe()`. On load with permission already granted it
re-uploads the existing subscription so the server and browser cannot drift.
A module-level guard prevents duplicate handler binding if the script is
included twice, and the permission prompt is never re-triggered automatically.

**Configuration**

```bash
python manage.py generate_vapid_keys --write-env .env
```

```env
WEBPUSH_VAPID_PUBLIC_KEY=<87-char base64url>
WEBPUSH_VAPID_PRIVATE_KEY=<43-char base64url>
WEBPUSH_VAPID_SUBJECT=mailto:admin@example.com
WEBPUSH_TTL=86400
WEBPUSH_MAX_SUBSCRIPTIONS_PER_USER=10
```

Only the public key is rendered into a page. The private key is read in
`providers/webpush.py` and passed to `pywebpush`; it is never in a template, an
API response, a payload, or a log line. Rotating the pair invalidates every
existing browser subscription.

Transport failures in `providers/http.py` log only the provider hostname and
exception class. They never log the request URL (Telegram embeds its token in
the path), request headers, or message bodies.

**Requirements** — `pywebpush==2.5.0` with its direct dependencies pinned in
`requirements/base.txt`. Web Push requires a secure context: `https://` or
`http://localhost`. A real subscription endpoint (FCM, Mozilla autopush, …) is
only reachable with internet access.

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

`tests/test_webpush.py` (34 tests) covers: the subscription endpoints
(anonymous, authentication, payload validation, non-https rejection, ownership,
limit, per-user unsubscribe, GET rejected), `/sw.js` serving and headers, the
public key being rendered while the private key never is, the unconfigured page,
the provider (missing keys, missing library, invalid subject, no subscription,
payload contents, 404/410 deactivation, one dead endpoint among several,
unexpected exceptions, no endpoint leakage in errors), dispatcher integration
(`SENT`/`SKIPPED`), and the VAPID command (writes an env file, replaces stale
values, never prints the private key).

No test contacts a push service: `pywebpush` is replaced through the provider's
`_load_webpush` seam.

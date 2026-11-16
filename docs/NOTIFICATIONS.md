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
| `TelegramLink` | 1:1 chat id, `is_verified` only after the bot webhook consumes a link token |
| `TelegramLinkToken` | SHA-256 of a single-use `/start` token, user, expiry, consumption |
| `WhatsAppLink` | 1:1 phone number, verification, `verified_at`, recorded opt-in and opt-out |
| `WhatsAppVerification` | Pending phone challenge: keyed code hash, expiry, attempts, consumption |

`NotificationDelivery` also stores `provider_message_id` (Telegram message id or
WhatsApp `wamid`), `provider_status`, and `provider_status_at`, which is how
asynchronous provider receipts are matched back and displayed.

Idempotency comes from `unique_delivery_per_notification_channel`.

## Channels

| Channel | Status | Requirement to deliver |
|---|---|---|
| In-app | `TESTED` | Always available; the notification row is the message |
| Web Push | `COMPLETED` (automated) | VAPID keys **and** `pywebpush` installed, plus an active browser subscription |
| Telegram | `IMPLEMENTED`, automated only | Enabled + token + bot username + webhook secret, plus a verified link |
| WhatsApp | `IMPLEMENTED`, automated only | Enabled + selected provider fully configured, plus a verified, opted-in number |

**Live delivery is not verified for either Telegram or WhatsApp.** No bot token,
Meta business account, approved template, or real phone number was available.
Every send path is covered by tests with fake transports; the provider API
requirements below are taken from the documented APIs, not observed traffic.

### Availability

`apps/notifications/availability.py` is the single source of truth. A channel is
available only when the operator enabled it **and** every setting it needs is
present (including webhook secrets and the public identifiers the connection
flow requires). The preferences matrix disables unavailable channels and shows
the reason, `target_channels()` refuses to create delivery rows for them, and
the operations page reports the same status. A stored preference for an
unavailable channel is preserved, not rewritten.

## Event types

`task.assigned`, `task.status_changed`, `task.commented`, `ticket.created`,
`ticket.assigned`, `ticket.commented`, `ticket.status_changed`,
`membership.changed`.

The actor is never notified about their own action. Inactive users receive
nothing.

## Preferences

`target_channels(user, event_type)` returns `[in_app]` plus every external
channel that is available (see above), where the user has a verified destination
**and** has not disabled that event type. Preferences are edited at
`/notifications/preferences/`, which renders an event × channel matrix and
upserts all combinations in one `bulk_create(update_conflicts=True)`. An
unavailable channel renders a disabled checkbox with its reason and its stored
value is left untouched.

The same page hosts the connection workflows: Telegram connect/disconnect, the
WhatsApp number form and verification instructions, the current push
subscription count, and **Send test message** for each connected channel. A
disconnect is the opt-out; no separate preference can keep a disconnected
channel delivering.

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

A single delivery can also be attempted immediately (`dispatch_delivery`), which
is used only by the user-facing test-message action. It takes the same row lock
and calls the same attempt function, so there is no second delivery pipeline.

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
title, body, and an absolute link built from `SITE_BASE_URL`. Text is sent
plain: user content containing Markdown characters used to fail with a
permanent 400 when `parse_mode=Markdown` was set.

Error classification: 400/401/403/404 are permanent (403 also unverifies the
link, because the user blocked the bot); 429 and transport failures stay
retryable and use the normal backoff.

**Connecting an account** (`/notifications/preferences/`):

1. The signed-in user presses **Connect Telegram**.
2. The server creates a 32-byte `secrets.token_urlsafe` token, stores only its
   keyed SHA-256, and shows a `https://t.me/<bot>?start=<token>` link once.
   Tokens expire after `TELEGRAM_LINK_TTL_SECONDS` (default 900) and at most
   `TELEGRAM_LINK_MAX_PER_HOUR` may be created per user per hour; a new token
   invalidates the previous one.
3. The user presses Start. Telegram calls the webhook with
   `X-Telegram-Bot-Api-Secret-Token`, which must equal
   `TELEGRAM_WEBHOOK_SECRET` (constant-time comparison).
4. The webhook consumes the token under `select_for_update`, binds the
   **chat id Telegram reports** to that user, and refuses a chat already linked
   to another account. A typed chat id is never accepted.
5. **Disconnect** deletes the link and spends any pending token.

The webhook lives at `POST /notifications/webhooks/telegram/`. Register it with:

```bash
curl -X POST "https://api.telegram.org/bot<token>/setWebhook" \
  -d "url=https://your-host/notifications/webhooks/telegram/" \
  -d "secret_token=<TELEGRAM_WEBHOOK_SECRET>"
```

The endpoint returns 404 when the secret is unset, 403 for a wrong secret, and
200 for valid updates it chooses to ignore, because Telegram retries non-2xx.

### WhatsApp

The domain depends on a small adapter contract (`providers/whatsapp/base.py`):
`delivery_problems()`, `configuration_problems()`, `send_template()`, and
`send_text()`, with explicit `supports_webhook` / `supports_inbound` flags.
Selection is `WHATSAPP_PROVIDER` → `providers/whatsapp/registry.py`; an unknown
name raises `WhatsAppConfigurationError` and the channel becomes unavailable.
There is no fallback. Adding a provider means adding an adapter and its factory;
no domain code changes.

Outbound delivery resolves its adapter through that same registry: the channel
provider holds no provider-specific code and no default adapter. Resolution is
lazy so a broken `WHATSAPP_PROVIDER` value makes WhatsApp `SKIPPED`
(`whatsapp provider is not configured`) instead of raising inside the dispatcher
for every channel. Tests inject an adapter object or register a factory in the
registry; both paths exercise the production code.

**Implemented adapter: `meta_cloud`** — the documented WhatsApp Business Cloud
API. `POST https://graph.facebook.com/v21.0/<phone_number_id>/messages` using a
pre-approved **template** (`WHATSAPP_TEMPLATE_NAME`, two body parameters) and
`Authorization: Bearer <access token>` in a header, never the URL.
Business-initiated messages cannot be free-form; that is a platform rule, not an
implementation shortcut. Free-form `send_text()` is used only for replies inside
an open customer service window. Requires a Meta business account, a phone
number id, an approved template, and internet access. Live delivery is
unverified.

Error classification: 400/401/403/404 and the documented permanent recipient
codes (e.g. 131026, 131047, 131053, 132000) are permanent; 429 and 5xx are
retryable. Details pass through the existing sanitizer before persistence.

**Connecting a number** (ownership is never taken from the form):

1. The user submits an E.164 number; the server normalizes it and rejects
   local-format input rather than guessing a country.
2. A six-digit code is generated with `secrets.randbelow`, stored only as a
   keyed hash, and shown to the signed-in user with a `wa.me` link that
   prefills `CONNECT <code>`.
3. The user sends that message **from the phone** to the business number.
   Meta delivers it to `POST /notifications/webhooks/whatsapp/`.
4. The webhook verifies `X-Hub-Signature-256` (HMAC-SHA256 of the raw body with
   `WHATSAPP_APP_SECRET`), matches the sender's number to an unexpired
   challenge, compares the code in constant time, and records
   `is_verified`, `verified_at`, and `opted_in_at`.
   Wrong codes burn one of `WHATSAPP_CHALLENGE_MAX_ATTEMPTS` (default 3); a
   spent or expired challenge can never verify. Challenges are limited to
   `WHATSAPP_CHALLENGE_MAX_PER_HOUR` per user and expire after
   `WHATSAPP_CHALLENGE_TTL_SECONDS` (default 600).
5. **Disconnect & opt out** sets `is_verified=False` and `opted_out_at`; the row
   is kept as the consent record. Reconnecting requires a new challenge.

Meta subscription setup:

```bash
# GET handshake (Meta calls this when you subscribe)
#   hub.mode=subscribe & hub.verify_token=$WHATSAPP_VERIFY_TOKEN & hub.challenge=...
# Callback URL
https://your-host/notifications/webhooks/whatsapp/
# Subscribe to the "messages" field so inbound messages and statuses arrive.
```

The GET handshake requires the configured verify token and returns the
challenge as `text/plain`. POSTs without a valid signature get 403, bodies over
512 KiB get 413, unknown objects are ignored with 200.

**Destination validation**: every POSTed change must carry
`metadata.phone_number_id` equal to the configured `WHATSAPP_PHONE_NUMBER_ID`.
A missing or malformed metadata block, another business number, or an
unconfigured server is ignored with `200` and a fixed log marker; no delivery,
link, or challenge is touched. A payload may contain several entries/changes —
each is validated independently, so a legitimate change is still processed when
another is for a different number. The GET verification handshake is unaffected.

**Delivery receipts**: statuses (`sent`, `delivered`, `read`, `failed`) update
`provider_status` inside a transaction that locks the delivery row with
`select_for_update()`, so concurrent or retried webhooks cannot both read the
old receipt and then overwrite each other. Ordering rules:

- `provider_status_at` holds only a timestamp the provider actually reported.
  A missing, non-numeric, zero, negative, or out-of-range timestamp is treated
  as *absent*; the server never substitutes its own receive time, so the two
  clock domains are never mixed. `NULL` means "no trusted provider time known".
- rank is `sent` < `delivered` < `read`; `failed` is terminal;
- a timestamped event older than the stored provider time is stale and ignored,
  even when its rank is higher;
- a timestamp-less event is ordered by rank alone. It never writes
  `provider_status_at`, so it cannot poison the stored value, and it cannot
  block a later valid event, which is still compared against the last trusted
  provider timestamp (or accepted when none exists);
- equal timestamps may move the rank forward; a duplicate event is a no-op;
- a `failed` event at or after the recorded provider time replaces a success and
  is then final; an older timestamped `failed` event is treated as stale. A
  timestamp-less `failed` event is accepted by rank and leaves the trusted time
  untouched. This is the documented conflict rule: a newer delivery failure is
  never silently discarded, and a late stale failure cannot erase a newer
  success;
- provider/server clock skew does not affect ordering, because no local clock
  reading is ever compared or stored.

The delivery's own retry state (`status`, `attempts`, `next_attempt_at`) is not
changed by a receipt; receipts record what the provider reported, while retries
remain the dispatcher's decision.

### Test messages

`POST /notifications/channels/<channel>/test/` (authenticated, POST, CSRF)
creates a real `Notification` with event type `channel.test` plus one delivery
for that channel, then calls `dispatcher.dispatch_delivery()` for that row. The
user sees the actual outcome: sent, skipped, failed, or queued for retry. A
channel that is unavailable or not connected is refused before any row is
written. The test message does not use the preferences matrix and is never sent
to `in_app`.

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
the path), request headers, or message bodies. Webhook handlers never log bodies
or headers either; the only webhook log lines are fixed markers such as
`telegram.webhook.linked`.

## Configuration quick reference

```env
# Telegram
TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=<bot token>
TELEGRAM_BOT_USERNAME=<bot username without @>
TELEGRAM_WEBHOOK_SECRET=<random 32+ bytes>
TELEGRAM_LINK_TTL_SECONDS=900
TELEGRAM_LINK_MAX_PER_HOUR=5

# WhatsApp (meta_cloud adapter)
WHATSAPP_ENABLED=true
WHATSAPP_PROVIDER=meta_cloud
WHATSAPP_PHONE_NUMBER_ID=<phone number id>
WHATSAPP_ACCESS_TOKEN=<system user token>
WHATSAPP_APP_SECRET=<Meta app secret>
WHATSAPP_VERIFY_TOKEN=<random string, also configured in Meta>
WHATSAPP_BUSINESS_NUMBER=<E.164 without +>
WHATSAPP_TEMPLATE_NAME=deskflow_notification
WHATSAPP_TEMPLATE_LANGUAGE=en
WHATSAPP_API_VERSION=v21.0
WHATSAPP_CHALLENGE_TTL_SECONDS=600
WHATSAPP_CHALLENGE_MAX_ATTEMPTS=3
WHATSAPP_CHALLENGE_MAX_PER_HOUR=5

NOTIFICATION_HTTP_TIMEOUT=10
```

`WHATSAPP_APP_SECRET` and `WHATSAPP_ACCESS_TOKEN` are distinct credentials: the
first verifies inbound webhooks, the second authenticates outbound sends.

## Operations

`/admin/ops/channels/` (staff only, `GET`, read-only) shows, per channel:
enabled/configured/available with the reason, connected-user counts, delivery
counts by status, last successful send, recently failed deliveries with their
sanitized error text, and the number of deliveries waiting on a retry. Only
status and reason strings are rendered; no setting value, token, phone number,
or webhook secret reaches the page.

Terminal `FAILED` deliveries can be requeued from the Django admin
(**Notification deliveries → Requeue selected failed deliveries**). That action
resets status to pending, attempts to 0, clears the old provider message id, and
leaves the rest of the row intact. It is the only requeue path and requires an
staff action, so there is no automatic infinite retry.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Channel shows “unavailable” with a setting name | That environment variable is empty on the server; values are never shown back |
| Telegram connect link does nothing | Webhook not registered, or `secret_token` does not match `TELEGRAM_WEBHOOK_SECRET` (Telegram then receives 403) |
| Telegram delivery `FAILED` with 403 | The user blocked the bot; the link is unverified and they must reconnect |
| WhatsApp never verifies | The webhook is not subscribed to `messages`, the signature fails, or the message came from a different number than the one entered |
| WhatsApp send fails after 24 h of inactivity | Business-initiated messages require an approved template; free-form replies only work inside the customer service window |
| Delivery is `SKIPPED: provider is not configured` | The dispatcher ran while the channel was disabled or before credentials were added |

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

`tests/test_channels.py` covers Telegram linking (hash-only storage, expiry,
replay, rate limit, duplicate chat, disconnect, webhook secret handling),
WhatsApp phone normalization, challenges (expiry, attempts, reuse, rate limit,
opt-in/opt-out/reconnect), adapter selection and payloads, error
classification, provider delegation, availability and preference gating,
test-message outcomes, delivery-receipt ordering, staff operations page, and
the admin requeue action.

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

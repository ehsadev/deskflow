# PHASE 10 — Notification core

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

A channel-independent notification model that business code can use without
knowing anything about Telegram, WhatsApp, or Web Push.

## Implemented

- `Notification` — recipient, actor, organization, event type, title, body, url,
  read state, optional task/ticket. In-app delivery *is* this row.
- `NotificationDelivery` — one row per (notification, channel) with status,
  attempts, `max_attempts`, `last_error`, `next_attempt_at`, `sent_at`.
  `unique_delivery_per_notification_channel` is the idempotency key.
- `NotificationPreference` — explicit opt-out; absence means enabled.
- `PushSubscription`, `TelegramLink`, `WhatsAppLink` — verified destinations.
- `preferences.py` — `user_has_channel()` and `target_channels()`: a channel is
  used only when a verified destination exists **and** the event type is enabled.
- `events.py` — task assigned / status changed, ticket created / assigned /
  status changed, comment added. Each decides recipients and message text using
  duck-typed objects, importing no task or ticket models.
- `services.notify()` — writes the notification and one delivery per channel,
  `IN_APP` immediately `SENT`, others `PENDING`. Skips self-notification and
  inactive recipients.
- UI: notification list (all/unread), open-and-mark-read, mark-all-read,
  preferences matrix; unread counter in the navigation via a context processor.

## Database changes

`notifications.0001_initial`: six tables, five constraints, two indexes.

## Verification (actual output)

`tests/test_notifications.py` — `NotificationCreationTests`,
`ChannelResolutionTests`, `NotificationAccessTests`:

- in-app delivery created and `SENT` with a timestamp
- the actor is not notified about their own action (returns `None`)
- inactive recipients are skipped
- assigning a task creates a `task.assigned` notification for the assignee
- duplicate channel delivery raises `IntegrityError` (idempotency holds)
- an unverified Telegram link produces no Telegram delivery; verifying it adds one
- a disabled preference removes that channel from delivery
- recipient sees 1 notification; an intruder gets **404** on someone else's
- mark-all-read touches only the caller's rows
- saving preferences enables the posted combination and disables the rest

## Security considerations

- All notification views filter on `recipient=request.user`.
- Notification content is assembled server-side from objects the recipient is
  already allowed to see; body length is truncated.
- No credentials are included in message payloads.

## Limitations

- `membership.changed` exists in the enum but nothing emits it yet.
- No digest/batching; one notification per event.
- Preferences are dense (32 rows per user after first save).

## Decisions

ADR-0006 (outbox + provider abstraction). Notifications are written in the
business transaction; nothing external is attempted there.

## Next phase

11 — Notification reliability (dispatcher, retries, failure handling).

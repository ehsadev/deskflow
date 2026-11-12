# ADR-0006 — Notification outbox and provider abstraction, without Celery

- **Status:** Accepted
- **Date:** 2026-11-12
- **Phase:** 10–11

## Context

Notifications must reach users over in-app, Web Push, Telegram, and WhatsApp.
External providers fail, rate-limit, and go down. A failed Telegram call must not
roll back a ticket that was already committed, and operators must be able to see
what was attempted.

## Options considered

1. **Send synchronously inside the request.** Simple; but a slow or failing
   provider degrades every business operation, and a rollback loses the message.
2. **Celery + Redis with retries.** Robust and conventional; adds a broker, a
   worker process, deployment changes, and a second state store — for a product
   whose throughput does not need it.
3. **`transaction.on_commit` calling the provider.** Prevents rollback damage,
   but still blocks the request and has no visible retry state.
4. **Transactional outbox + dispatcher command.** Durable rows written with the
   business change; delivery attempted later with persisted status and bounded
   retries.

## Decision

Option 4, plus a provider interface so channels are additive:

- `notify()` writes `Notification` + one `NotificationDelivery` per eligible
  channel, in the caller's transaction. It performs **no** network I/O.
- `manage.py dispatch_notifications` selects due deliveries, locks each row with
  `select_for_update`, calls the channel provider, and persists the outcome.
- Retry: exponential backoff `min(30·2^(n-1), 3600)` capped by
  `NOTIFICATION_MAX_ATTEMPTS` (default 5). Non-retryable outcomes fail
  immediately.
- `unique_delivery_per_notification_channel` makes delivery idempotent.
- Providers implement `is_configured()` and `send()`; an unconfigured provider
  yields `SKIPPED`, which is recorded rather than retried.

## Consequences

**Positive**

- No broker, no extra process type, no second source of truth.
- Every attempt is queryable: status, attempts, error text, next attempt time.
- Adding a channel touches only `providers/` and `preferences.py`.
- Offline deployments degrade to `SKIPPED` instead of erroring.

**Negative / accepted**

- Delivery is not immediate: latency equals the dispatcher cadence.
- Someone must schedule the command; there is no built-in scheduler.
- Two dispatchers running concurrently are safe but redundant.
- If throughput ever demands it, the same tables can be drained by a Celery task
  without changing the write path — a migration of the worker, not the model.

## Alternatives rejected

Channels (`django-channels`), Kafka, or an external queue would all be more
infrastructure than the requirement justifies.

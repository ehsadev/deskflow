# PHASE 11 — Notification reliability

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

Make external delivery durable, retryable, idempotent, and observable — without
adding a broker.

## Implemented

- `providers/base.py` — `NotificationProvider` protocol (`channel`,
  `is_configured`, `send`) and the frozen `DeliveryOutcome` value object with
  `sent()`, `skipped()`, `failed(retryable=…)`.
- `providers/http.py` — stdlib JSON POST returning `(ok, detail)`, with
  `HTTPError` body capture; injectable so tests never open a socket.
- `providers/registry.py` — lazy registry plus `register_provider` /
  `reset_providers` for tests.
- `dispatcher.py` — `dispatch_due(limit)`:
  - selects `status=pending AND next_attempt_at <= now`
  - locks each row with `select_for_update`
  - marks `SKIPPED` when the provider is unconfigured
  - persists `SENT` with `sent_at`, or schedules a retry, or marks `FAILED`
  - isolates failures: one exploding delivery does not abort the batch
- `NotificationDelivery.schedule_retry()` — `attempts += 1`, backoff
  `min(30·2^(n-1), 3600)` seconds, `FAILED` at `max_attempts`
- `manage.py dispatch_notifications [--limit N]` with a summary line.

## Why not Celery

See ADR-0006. The requirement is a durable, retryable log with visible state; a
table plus a command satisfies it and adds no new process, broker, or failure
mode. The write path would not change if a worker were introduced later.

## Verification (actual output)

`tests/test_notifications.py` — `DispatcherTests`, using a `FakeProvider`
registered through the registry:

| Scenario | Expected | Result |
|---|---|---|
| Telegram provider, no token | `SKIPPED`, report.skipped = 1 | pass |
| Successful send | `SENT`, `sent_at` set, provider called once | pass |
| Transient failure | `PENDING`, attempts = 1, future `next_attempt_at`, report.retry_scheduled = 1 | pass |
| Retries exhausted (max 2) | `FAILED`, attempts = 2, report.failed = 1 | pass |
| Non-retryable failure | `FAILED`, not retried | pass |
| Second dispatch of a sent delivery | provider called once total | pass |
| Provider raises | batch continues, `report.errors` non-empty | pass |

```
Ran 114 tests in ~90s
OK
```

## Security considerations

- Provider credentials come from settings/environment and are only used to build
  the outbound URL; they are never logged or stored on the delivery row.
- Error text stored on deliveries is truncated to 2000 characters and contains
  provider responses, which may include ids — a conscious trade for diagnosability.
- Telegram 403 deactivates the link so a blocked bot is not hammered.

## Limitations

- No scheduler is bundled; the command must be scheduled externally.
- No dead-letter queue or operator retry UI (rows can be reset manually).
- Concurrency safe per row, but there is no global "only one dispatcher" lock.
- HTTP timeout is fixed at 10 seconds.

## Decisions

Bounded retries by default (5) with exponential backoff capped at one hour;
non-retryable outcomes fail fast. Terminal failures stay in the table rather than
disappearing.

## Next phase

12 — Web Push (blocked on an uninstalled dependency and missing keys).

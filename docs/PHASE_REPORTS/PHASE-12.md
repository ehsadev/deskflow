# PHASE 12 — Web Push

**Status:** `BLOCKED` (provider and storage complete; activation impossible in
this environment)

**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

Deliver notifications to a browser through the Web Push protocol, with clean
handling of revoked subscriptions.

## Implemented

- `PushSubscription` — user, unique endpoint, `p256dh`, `auth`, user agent,
  `is_active`, `last_success_at`.
- `WebPushProvider` — lazy import of `pywebpush`; builds a JSON payload
  (`title`, `body`, `url`, `notification_id`); iterates active subscriptions;
  deactivates a subscription on 404/410; returns `SKIPPED` when keys or the
  library are absent.
- `POST /notifications/push/subscribe/` — validates the payload shape, requires
  an `https://` endpoint, upserts by endpoint for the current user.
- `POST /notifications/push/unsubscribe/` — deactivates by endpoint.
- `WEBPUSH_VAPID_*` settings and `.env.example` entries.

## Why blocked

Three prerequisites are genuinely missing, and faking them would produce a
feature that silently cannot work:

1. **`pywebpush` is not installed.** Web Push requires ECDH key agreement,
   HKDF, and a VAPID-signed JWT. Implementing that by hand is not justified, and
   adding a dependency was not required to complete the rest of the system.
2. **No VAPID key pair exists.** `is_configured()` therefore returns false.
3. **No service worker or client subscribe script.** Without them the browser
   never produces a subscription, so no endpoint could be stored even with keys.

## What the system does today

- No user has a `PushSubscription`, so no Web Push delivery row is ever created.
- If one were created, the dispatcher would mark it `SKIPPED`
  (`VAPID keys are not configured`) — recorded, not lost, and not retried.

## Verification

The channel-resolution and dispatcher paths are covered by tests at the
notification level (verified destinations, `SKIPPED` when unconfigured). The
provider itself has **not** been exercised against a real push service, and this
report does not claim otherwise.

## Activation steps (next session)

```bash
pip install pywebpush            # then pin it in requirements/base.txt
python -c "from py_vapid import Vapid02; v=Vapid02(); v.generate_keys(); ..."  # or any VAPID generator
# set WEBPUSH_VAPID_PUBLIC_KEY / WEBPUSH_VAPID_PRIVATE_KEY / WEBPUSH_VAPID_SUBJECT
```

Then add:

- `static/js/push.js` — register the service worker, request permission,
  `pushManager.subscribe({userVisibleOnly: true, applicationServerKey})`, POST the
  subscription to `/notifications/push/subscribe/` with the CSRF token.
- `static/js/sw.js` — `push` event → `showNotification`, `notificationclick` →
  focus/open `url`.
- A "Enable browser notifications" control on the preferences page.

Web Push requires a secure context: `https://` or `localhost`.

## Limitations

- Single payload shape; no actions, badges, or icons configured.
- No subscription refresh or per-device management UI.

## Next phase

13–14 — Messaging integrations (Telegram, WhatsApp).

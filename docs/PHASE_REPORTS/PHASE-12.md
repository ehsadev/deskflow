# PHASE 12 — Web Push

**Status:** `COMPLETED` (automated verification; live push-service delivery not
observed — see [Manual verification still required](#manual-verification-still-required))

**Date:** 2026-11-13
**Previous state:** `BLOCKED` at `f557e9a` — provider and storage existed, but no
dependency, no keys, and no browser half.

## Objective

Deliver notifications to a browser through the Web Push protocol, with clean
handling of revoked subscriptions and no change to the existing outbox design.

## Why it was blocked before, and what changed

| Blocker at `f557e9a` | Resolution |
|---|---|
| `pywebpush` not installed | `pywebpush==2.5.0` plus its five direct dependencies pinned in `requirements/base.txt` |
| No VAPID key pair | `manage.py generate_vapid_keys`; a pair is now written into `.env` |
| No service worker | `static/js/sw.js` served at `/sw.js` |
| No client subscription script | `static/js/push.js` with a preferences panel |

## Architecture decisions

**The service worker is served by a view, not by static files.** A worker's
scope is bounded by its own URL: `/static/js/sw.js` could only control
`/static/js/`, so it could never receive a page's push events. `config/urls.py`
maps `/sw.js` to `apps.notifications.views.service_worker`, which reads the file
from `static/js/` and returns it with `Service-Worker-Allowed: /` and
`Cache-Control: no-store`. The JavaScript stays in one place, no bundler is
introduced, and the worker gains root scope.

**The browser half is plain ES5-compatible JavaScript.** No build system, no
framework, no dependency. It is loaded with `defer` on the preferences page only.

**VAPID keys are one env var each.** `pywebpush` accepts a base64url private key
string and resolves it through `py_vapid.Vapid.from_string`, so the pair fits in
`WEBPUSH_VAPID_PRIVATE_KEY` / `_PUBLIC_KEY` without a PEM file on disk or a path
that must exist at runtime.

**Nothing about the outbox changed.** `dispatch_due` still owns retries and
delivery state; the provider still implements `is_configured()` / `send()` and
returns a `DeliveryOutcome`. No network I/O moved inside a business transaction.

## Implementation

### Dependency

`requirements/base.txt`:

```
pywebpush==2.5.0
aiohttp==3.14.5
cryptography==50.0.2
http-ece==1.2.1
py-vapid==1.9.6
requests==2.34.2
```

`pywebpush` also pulls `cffi`, `pycparser`, `certifi`, `charset-normalizer`,
`urllib3`, `multidict`, `yarl`, `frozenlist`, `aiosignal`, `attrs`, `propcache`
and `aiohappyeyeballs`. `cryptography` and `cffi` are binary wheels, so the
offline wheelhouse must be built on the target platform
(`OFFLINE_DEVELOPMENT.md`).

The runtime import stays lazy (`_load_webpush()`), so a deployment without the
package still starts.

### VAPID configuration

`apps/notifications/management/commands/generate_vapid_keys.py`

```bash
python manage.py generate_vapid_keys                      # print the pair
python manage.py generate_vapid_keys --write-env .env     # write, print only the public key
```

- `--write-env` rewrites the three `WEBPUSH_VAPID_*` lines in place, preserves
  everything else, and appends what is missing.
- With `--write-env` the private key is **never** printed, so it cannot land in a
  log or a transcript.
- `--subject` must be a `mailto:` or `https:` URI; anything else is refused.

Settings gained `WEBPUSH_TTL` (default 86400) and
`WEBPUSH_MAX_SUBSCRIPTIONS_PER_USER` (default 10).

### Provider

`apps/notifications/providers/webpush.py`

- `is_configured()` requires a key pair, a **valid** subject and the library.
- Payload `{title, body, url, notification_id}`, truncated, and re-trimmed if it
  would exceed 3 KiB.
- Each active subscription is attempted independently.
- HTTP 404/410 → `is_active=False`; other statuses and unexpected exceptions
  leave the subscription usable and are recorded by id + status only.
- Success stamps `last_success_at`.
- Endpoints that are not `https` are deactivated rather than sent to.

### Endpoints

| Route | Method | Behaviour |
|---|---|---|
| `/notifications/push/subscribe/` | POST | `201` created / `200` updated / `400` invalid / `403` foreign endpoint |
| `/notifications/push/unsubscribe/` | POST | JSON (`{"deactivated": n}`) or form redirect |

Validation: authentication, POST-only, CSRF, `endpoint` must be `https` with a
host and ≤ 500 characters, `p256dh`/`auth` must be base64url, a malformed body is
`400`, and a user may hold at most `WEBPUSH_MAX_SUBSCRIPTIONS_PER_USER` active
subscriptions.

### Service worker (`static/js/sw.js`, `/sw.js`)

- `push` → JSON payload, then plain text, then defaults; `showNotification` with
  a per-notification `tag`.
- `notificationclick` → focus an existing same-origin window and navigate it, or
  `openWindow`.
- `safeUrl()` keeps only same-origin `http(s)` paths; everything else becomes
  `/notifications/`.

### Browser client (`static/js/push.js`) and UI

`/notifications/preferences/` gained a **Browser notifications** panel showing
permission/subscription state, Enable and Disable buttons, and a live feedback
line. The panel carries the public key, endpoint URLs and CSRF token as data
attributes; it never receives the private key.

The client registers the worker, requests permission **only** on click, converts
the base64url public key to `applicationServerKey`, subscribes, and POSTs with
`X-CSRFToken`. Once permission is `denied` it hides both actions and explains
why, instead of offering a click that cannot work. On load with permission
`granted` it silently re-uploads an existing subscription so browser and server
cannot drift, and a module-level guard prevents duplicate handler binding.

## Files

**Added**

- `static/js/sw.js`, `static/js/push.js`
- `apps/notifications/management/commands/generate_vapid_keys.py`
- `tests/test_webpush.py`

**Modified**

- `apps/notifications/providers/webpush.py`, `apps/notifications/views.py`
- `config/settings/base.py`, `config/urls.py`
- `templates/notifications/preferences.html`
- `requirements/base.txt`, `.env.example`
- `docs/NOTIFICATIONS.md`, `SECURITY.md`, `DEVELOPMENT_GUIDE.md`,
  `OFFLINE_DEVELOPMENT.md`, `PROJECT_STATUS.md`, `ROADMAP.md`, `CHANGELOG.md`

**Database:** none. `PushSubscription` already had every column needed, so there
is no new migration and `makemigrations --check` reports no changes.

## Security changes

| Change | Reason |
|---|---|
| Foreign endpoint → `403` instead of reassignment | A subscription is a capability URL; taking one over diverts another user's notifications |
| Endpoint ownership lookup before `update_or_create` | The previous upsert keyed only on `endpoint` and could reassign `user` |
| base64url + https + length validation | Garbage must not reach the push library |
| Per-user subscription cap | Bounds fan-out per notification |
| Same-origin-only URL in the worker | A crafted payload must not open an arbitrary site |
| Private key never printed by `--write-env` | Keeps the credential out of logs/transcripts |
| Errors record id + status only | Response bodies can echo the capability URL |

Nothing was weakened: both endpoints remain authentication-gated, POST-only and
CSRF-protected, and unsubscribe remains scoped to `user=request.user`.

## Verification actually performed

```
manage.py check                          → System check identified no issues (0 silenced).
manage.py makemigrations --check --dry-run → No changes detected
manage.py test tests                     → Ran 148 tests … OK   (114 before, +34)
```

`manage.py test tests.test_webpush -v 1` → 34 tests, OK.

Live checks against `runserver` on `127.0.0.1:9000`:

- `GET /sw.js` → `200`, `Content-Type: application/javascript`,
  `Service-Worker-Allowed: /`, `Cache-Control: no-cache, no-store, must-revalidate`.
- Preferences page rendered in Chromium: `push.js` loaded (`200`), **no console
  errors**, 87-character public key present in the DOM, private key name absent.
  This browser has notifications blocked, so the UI correctly showed
  "Blocked. Allow notifications…" with no action buttons.
- With permission and `pushManager` stubbed in the page (no real push service
  contacted), the panel drove the real endpoints: `POST
  /notifications/push/subscribe/ → 201`, a `PushSubscription` row stored with the
  real user agent, UI switching to "Enabled on this browser."; then
  `POST /notifications/push/unsubscribe/ → 200`, the row became `is_active=False`,
  and the UI returned to "Not enabled on this browser."

Temporary user and its subscription were deleted afterwards; the database is
back to its prior state.

## Manual verification still required

Not claimed, and not verifiable here:

1. **A real notification arriving in a real browser.** That needs a reachable
   push service (FCM/autopush) and a browser whose notification permission is
   genuinely `granted`. This machine's Chromium reports `denied`, and the test
   suite must never contact a push service.
2. **A real mouse click** through the panel. The flows above were driven by
   dispatched DOM clicks that produced genuine HTTP requests and database
   changes; the browser-automation harness's synthetic click did not reach the
   button, which was not reproduced as a page defect (`elementFromPoint` returns
   the button, listeners are bound before the guards, and `.click()` works).
3. **Service worker behaviour on a non-localhost origin**, where `https` and the
   `Service-Worker-Allowed` header matter in practice.

To complete them manually:

```bash
python manage.py generate_vapid_keys --write-env .env
python manage.py runserver 8000
# sign in → /notifications/preferences/ → Enable browser notifications
python manage.py dispatch_notifications
```

## Limitations

- Single payload shape: no icons, actions, badges, or `requireInteraction`.
- No per-device management UI; the panel manages the current browser only. The
  count of active subscriptions is shown.
- No `pushsubscriptionchange` handler: a browser that silently rotates its
  endpoint is re-synced the next time the user loads the preferences page.
- Rotation of the VAPID pair invalidates every existing subscription.

## Next phase

13–14 (Telegram, WhatsApp) are implemented and await live credentials; 16–19 are
in progress. See `ROADMAP.md`.

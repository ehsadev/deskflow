# External Integrations

DeskFlow integrates with external services for notification delivery, authentication, and operational concerns. All integrations are optional and configured via environment variables.

## Notification Channels

| Channel | Implementation | Status |
|---|---|---|
| **In-app** | Database-backed notification records; displayed in UI | Implemented |
| **Web Push** | Optional dependency; provider adapters available | Partially implemented (see notes) |
| **Telegram** | Bot webhook, single-use hashed token, test message | Implemented (tested with fake transports) |
| **WhatsApp** | Meta Cloud adapter, inbound code verification, signed webhooks | Implemented (tested with fake transports) |

### Telegram Integration

- **Connection lifecycle**: User starts a conversation with the bot → bot sends `/start` token → application verifies token via webhook → `TelegramLink` created with `is_verified=True`.
- **Availability gating**: Channels can be enabled/disabled per organization; unavailable channels cannot send messages.
- **Test message**: Staff can send a real test message per channel from `/admin/ops/channels/`.
- **Live delivery**: No bot token was available during development, so live delivery is unverified; every path is tested with fake transports.
- **Configuration**: `TELEGRAM_BOT_TOKEN`, `DJANGO_LOGIN_TRUST_X_FORWARDED_FOR` (separate from Telegram).

### WhatsApp Integration

- **Provider selection**: One implemented adapter (`meta_cloud`); additional adapters can be added.
- **Inbound code verification**: User sends a code from their phone number to the business account; provider webhook proves ownership with signed idempotent webhooks.
- **Signed idempotent webhooks**: Provider signs webhook payload; DeskFlow verifies the signature to prevent replay.
- **Delivery receipts**: Tracked monotonically; WhatsApp status is the provider's own vocabulary, kept verbatim.
- **Opt-in/opt-out**: Recorded consent is stored; business-initiated messages require recorded opt-in.
- **Live delivery**: No Meta account, approved template, or phone number was available, so live delivery is unverified.
- **Configuration**: `WHATSAPP_PHONE_NUMBER`, `META_CLOUD_ACCESS_TOKEN`, `META_CLOUD_VERIFY_TOKEN`.

### SMTP / Email

- **Configuration**: `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `DEFAULT_FROM_EMAIL`.
- **Delivery**: Django's `send_mail()` with `fail_silently=False`; delivery failures are logged but do not turn registration or password reset into 500 errors.
- **Verification resend**: Throttled per IP and per address using the same database counters as login throttling (`VERIFICATION_RESEND_MAX`, `VERIFICATION_RESEND_WINDOW`).
- **Password reset allowance**: Same mechanics; `PASSWORD_RESET_REQUEST_MAX`, `PASSWORD_RESET_REQUEST_WINDOW`.

## Access Control Migration

Phase 6's code exists and is tested, but operationally nothing has been observed:

- **Resolver** (`apps/organizations/permissions.py`): one resolver, per-request mode switch (`apps/access/mode.py`), tenant middleware (`apps/organizations/middleware.py`), call-site conversion (`apps/access/integration.py`), queryset policies, and Shadow Mode with denial classification and observation-evidence tooling (`apps/access/observation.py`).
- **`ACCESS_CONTROL_MODE`**: remains `legacy`; no real Shadow Mode cycle has run.
- **`EXTERNAL_MEMBERSHIP_ROLLOUT`**: remains `disabled`.
- **Readiness blockers**: release-owner approval trust anchor and attested build identity are not yet defined (see `ADR-0007`).

## Deployment Infrastructure

- **Reverse proxy** (Nginx): documented in `DEPLOYMENT.md` reference config; not yet deployed.
- **TLS termination**: not yet observed in production; the application must remain loopback-only; direct exposure lets a client spoof `X-Forwarded-Proto`.
- **SMTP delivery**: local rehearsal complete; production delivery unverified.
- **Build attestation**: ADR-0007 records the architecture for the attested build identity — an offline-signed release manifest re-verified in the running process, with an independent root-owned trust policy outside the release tree. No manifest, signature, key, reviewed key table, trust policy, high-water mark, installer, or verifier exists yet — `UNATTESTED` still blocks every evidence record.

## Configuration Environment Variables (selected)

| Variable | Meaning | Default / Range |
|---|---|---|
| `DJANGO_SECRET_KEY` | Django signing key | required |
| `LOGIN_THROTTLE_ENABLED` | Enable login throttling | `True` |
| `LOGIN_MAX_FAILURES` | Max failures per (email, IP) pair | `5` |
| `LOGIN_IP_MAX_FAILURES` | Max failures per IP alone | `20` |
| `LOGIN_FAILURE_WINDOW` | Window in seconds | `900` (15 min) |
| `LOGIN_LOCKOUT_DURATION` | Lockout duration in seconds | `900` (15 min) |
| `VERIFICATION_RESEND_MAX` | Max resend attempts per IP/email | `5` |
| `VERIFICATION_RESEND_WINDOW` | Window in seconds for resend | `3600` (1 h) |
| `PASSWORD_RESET_REQUEST_MAX` | Max password reset requests per IP/email | `5` |
| `PASSWORD_RESET_REQUEST_WINDOW` | Window in seconds for reset requests | `3600` (1 h) |
| `NOTIFICATION_MAX_ATTEMPTS` | Max delivery attempts per channel | from settings |
| `DJANGO_LOGIN_TRUST_X_FORWARDED_FOR` | Trust X-Forwarded-For header | `False` |
# PHASES 13–14 — Telegram and WhatsApp integrations

**Status:** `IMPLEMENTED` (live delivery unverified: no credentials available)

**Date:** 2026-11-12
**Commit:** `f557e9a`

These two phases share one architecture and are reported together to avoid
duplicating the same explanation.

## Objective

Add two external messaging channels without letting either one leak into domain
logic or into business transactions.

## Implemented

### Telegram (Phase 13)
- `TelegramLink` — 1:1 per user, unique `chat_id`, `is_verified` only after the
  user has started a conversation with the bot (a bot cannot initiate contact).
- `TelegramProvider` — `sendMessage` with title, body, and an absolute link built
  from `SITE_BASE_URL`; Markdown parse mode; previews disabled.
- `403` from Telegram means the user blocked the bot: the link is marked
  unverified and the delivery fails **without** retry.
- Token read from `TELEGRAM_BOT_TOKEN`; transport injectable for tests.

### WhatsApp (Phase 14)
- `WhatsAppLink` — 1:1, unique phone number, verification flag, and a recorded
  `opted_in_at` (business-initiated messages require opt-in).
- `WhatsAppProvider` — sends a **template** (`deskflow_notification` by default)
  with two body parameters, because the Cloud API forbids free-form
  business-initiated text. This is a platform rule, not a shortcut.
- Requires `WHATSAPP_PHONE_NUMBER_ID` and `WHATSAPP_ACCESS_TOKEN`; sends nothing
  without a verified, opted-in recipient.
- Specific rejection codes mark the delivery non-retryable.

### Shared
- Both use `providers/http.py` (stdlib, injectable) and return
  `DeliveryOutcome`s instead of raising.
- Both are registered in `providers/registry.py`; neither is referenced by
  `tasks`, `tickets`, or `activity`.

## What is verified, and what is not

| Claim | Evidence |
|---|---|
| A channel is used only with a verified destination | `ChannelResolutionTests` (passing) |
| An unconfigured provider yields `SKIPPED` | `DispatcherTests` (passing) |
| Retry/backoff and terminal failure work | `DispatcherTests` (passing, fake provider) |
| The Telegram payload is well-formed | Code review only — no live call |
| Telegram delivery reaches a real user | **Not verified** — no bot token |
| WhatsApp delivery reaches a real number | **Not verified** — no Meta account or approved template |

No part of this report claims a live message was delivered.

## Activation requirements

### Telegram
1. Create a bot with @BotFather, set `TELEGRAM_BOT_TOKEN`.
2. The user must `/start` the bot; record their `chat_id` and set
   `is_verified=True` (a linking endpoint is not built; use the admin).
3. Run the dispatcher and inspect `NotificationDelivery.last_error`.

### WhatsApp
1. Meta Business account, WhatsApp Business phone number, permanent access token
   in `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`.
2. Create and get approval for a template with two body parameters; set
   `WHATSAPP_TEMPLATE_NAME` if it differs.
3. Record the user's number with `opted_in_at` set and `is_verified=True`.
4. WhatsApp is **not free**; per-conversation pricing applies.

## Security considerations

- Tokens are never logged, never sent to the browser, never committed.
- Recipients must be verified and opted in; no "guess the number" path exists.
- External responses are truncated before storage.
- A blocked bot stops deliveries immediately rather than retrying.

## Limitations

- No account-linking flow for either channel; links are created via the admin.
- No delivery receipt/webhook handling (WhatsApp status callbacks are not consumed).
- Template parameters are fixed at two.

## Decisions

Provider contract plus registry (ADR-0006). Channel activation is configuration,
not code, which is what allows these phases to be "implemented but inactive"
without leaving dead branches in domain code.

## Next phase

15 — REST API.

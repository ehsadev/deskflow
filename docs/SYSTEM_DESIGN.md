# System design

## 1. Onboarding

```
Register ──► account (no organization)
                  │
                  ├─ create organization ──► creator becomes owner
                  │
                  └─ accept invitation ──► membership with invited role
```

Registration deliberately grants no data access. A user with no membership
cannot reach any tenant page: `organization_required` redirects them to the
organization list, which offers both "create one" and "wait for an invitation".

The redirect is intentional. An earlier version raised `PermissionDenied` here,
which produced a bare 403 page immediately after signup — technically correct
and practically a dead end, since the user had done nothing wrong and the page
could not tell them what to do. Isolation is unchanged: with no membership there
is no tenant data to scope to in the first place.

## 2. Organization selection

`CurrentOrganizationMiddleware` runs on every request:

1. If anonymous, set all organization attributes to `None`.
2. Otherwise load `Membership.objects.filter(user, is_active=True,
   organization__is_active=True).select_related("organization")` — one query.
3. Read `current_organization_id` from the session.
4. If it matches one of those memberships, use it; otherwise fall back to the
   first membership and rewrite the session.
5. Attach `organization`, `membership`, `organization_role`, `memberships`.

Because the session value is re-validated against the database, removing a
member takes effect on their next request. Switching organizations is a POST
that re-checks membership before writing the session id.

## 3. Invitations

```
Admin enters email
        │
        ├── account exists ──► Membership created immediately
        │
        └── no account ──► Invitation(email, role, token, expires_at=+14d)
                                   │
                        invited person registers
                                   │
                        GET /invitations/<token>/
                                   │
                        email must match invitation.email  (else 403)
                                   │
                        transaction: lock invitation, create/reactivate
                                     membership, mark accepted
```

A conditional unique constraint allows only one *pending* invitation per
(organization, email). Expired or revoked invitations cannot be consumed; the
check is repeated under `select_for_update` so two concurrent accepts cannot
both succeed.

## 4. Task lifecycle

```
BACKLOG ──► TODO ──► IN_PROGRESS ──► IN_REVIEW ──► DONE
   │          │            │              │           │
   │          ├──► BLOCKED ┘              │           └──► IN_PROGRESS (reopen)
   └──────────┴──► CANCELLED ◄────────────┘
```

- The table lives in `tasks/transitions.py`; forms and the API reuse it.
- `change_task_status()` locks the row, validates the transition, sets or clears
  `completed_at`, then records activity and creates notifications — all in one
  transaction.
- An invalid transition raises `ValidationError`; the row is untouched.
- `status` is excluded from the edit form and is read-only in the API; it can
  only move through the transition action.

## 5. Ticket lifecycle and numbering

```
OPEN ──► IN_PROGRESS ──► WAITING_ON_REQUESTER ──► RESOLVED ──► CLOSED
 │            │                     │                │           │
 └────────────┴─────────────────────┴────────────────┘           │
                          OPEN ◄─────────────────────────────────┘
```

Numbering is per organization, not global. `create_ticket()` runs in a
transaction that takes `SELECT … FOR UPDATE` on the organization row, reads
`MAX(number)`, and inserts `max + 1`. The `(organization, number)` unique
constraint is the backstop; the lock is what prevents spurious violations under
concurrent submissions.

Resolution and closing set `resolved_at` / `closed_at`; reopening clears them.

## 6. Comments and activity

`add_comment()` validates a non-empty body and exactly one target (`task` XOR
`ticket`), writes the `Comment`, records an `Activity`, and asks the notification
layer to inform the people invested in the target — never the author.

The activity ledger is append-only in practice: the admin registers `Activity`
as read-only with add/change disabled.

## 7. Notifications

```
business transaction
   └── notify(recipient, event_type, title, …)
          ├── Notification row
          └── one NotificationDelivery per eligible channel
                 IN_APP    → SENT immediately (the row is the message)
                 external  → PENDING, next_attempt_at = now
                              │
              (transaction commits — no network I/O yet)
                              │
        manage.py dispatch_notifications
                              │
              provider.is_configured()? ── no ──► SKIPPED (recorded)
                              │ yes
                       provider.send()
                     ┌────────┴────────┐
                  SENT              FAILED/SKIPPED
                     │                  │
              sent_at set      retry with backoff
                               or FAILED after max attempts
```

Properties this buys:

- A failing WhatsApp call cannot roll back a committed ticket.
- Every attempt is visible in the database with its error text.
- Delivery is idempotent per (notification, channel) thanks to a unique
  constraint.
- Retries are bounded by `NOTIFICATION_MAX_ATTEMPTS` with exponential backoff
  capped at one hour.

## 8. Dashboards

Each figure is a `count()` over an indexed, organization-scoped filter, plus a
few small `select_related` lists capped with slices. The page therefore stays a
fixed number of queries regardless of data volume, and it cannot show another
tenant's numbers because every queryset starts from `request.organization`.

## 9. Failure behaviour

| Failure | Result |
|---|---|
| Database unavailable | `/healthz/` returns 503 with a detail message |
| External provider not configured | deliveries marked `SKIPPED`, business data intact |
| External provider 5xx | retry with backoff, then `FAILED` |
| Recipient blocked the bot (Telegram 403) | link marked unverified, delivery `FAILED`, not retried |
| Push endpoint gone (404/410) | subscription deactivated, delivery continues for others |
| Concurrent ticket creation | serialized by the organization row lock |
| Concurrent invitation accept | serialized by `select_for_update` |
| Foreign object id in a URL | 404 |

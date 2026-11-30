# End-to-End Data Flows

DeskFlow data flows through well-defined pipelines, from entry point to persistence or external delivery. Each flow is scoped to the active organization and authorized by the middleware-resolved membership.

## 1. User Registration Flow

```mermaid
flowchart TD
    A[Visitor lands on /] --> B{Register form}
    B -->|valid email| C[create_user(email, password)]
    C -->|UserManager.create_user| D[User saved with is_active=True]
    D --> E[send_verification_email(user)]
    E -->|send_mail| F[Email sent with verification link]
    F -->|link /accounts/verify/uid/token| G[User opens verification link]
    G -->|token generator| H[email_verified_at set]
    H --> I[Account now verified]
    I --> J[Sign in succeeds]
    J --> K[Create organization workflow]
    K --> L[add_or_invite_member() validates verification]
    L -->|verified| M[Membership created internal]
    L -->|unverified| N[Invitation created instead]
    N --> O[Invitee signs in, accepts invitation]
    O -->|re-verifies| P[Membership upgraded internal]
```

**Key points:**
- Registration creates an **unverified** account; `email_verified_at` is `None`.
- A verified address is required to create an organization or accept invitations.
- Email verification is bound to the address; changing an email clears verification.

## 2. Login & Lockout Flow

```mermaid
flowchart TD
    A[POST /accounts/login/] --> B{EmailBackend.authenticate()}
    B -->|throttling check| C[login_lockout_remaining(request, email)]
    C -->|within lockout| D[return None (same error as wrong password)]
    C -->|not locked out| E[UserModel.objects.get(email__iexact=email)]
    E -->|password check| F[user.check_password(password)]
    F -->|success| G[throttling.clear_login_failures(request, email)]
    F -->|failure| H[throttling.record_login_failure(request, email)]
    H --> I[ThrottleCounter increment under row lock]
    I -->|limit reached| J[locked_until set, future logins return None]
    I -->|not yet locked| K[return user]
    K --> L[login proceeds, session set]
```

**Key points:**
- Two counters: per (email, IP) pair and per IP alone.
- Defaults: 5 failures per pair in 900 s, 20 per IP in 900 s, 900 s lockout.
- A successful login deletes the counter; failure inside lockout returns generic error.
- `X-Forwarded-For` is ignored unless `LOGIN_TRUST_X_FORWARDED_FOR` is enabled.

## 3. Task Creation Flow

```mermaid
flowchart TD
    A[POST /tasks/] --> B{organization_required middleware}
    B --> C[resolve request.organization from session]
    C --> D[TaskForm validation]
    D -->|valid| E[form.save(commit=False)]
    E --> F[clean(): validate team, project, organization]
    F -->|valid| G[services.create_task()]
    G -->|under transaction| H[Task saved with organization, project, team]
    H --> I[ProjectTeam.get_or_create(project, team)]
    I --> J[Activity.record() appended]
    J --> K[Response 201]
```

**Key points:**
- `Task.clean()` enforces: team belongs to same organization as project, team is connected to project via `ProjectTeam`.
- Assignee **eligibility** is validated by the operations that introduce an assignment, not by `clean()`.
- The responsible team is required for new tasks; legacy rows may have `NULL`.

## 4. Ticket Creation Flow

```mermaid
flowchart TD
    A[POST /tickets/] --> B{organization_required middleware}
    B --> C[resolve request.organization from session]
    C --> D[TicketForm validation]
    D -->|valid| E[form.save(commit=False)]
    E --> F[clean(): validate organization, requester, category]
    F -->|valid| G[services.create_ticket()]
    G -->|under transaction| H[Ticket saved with sequential number]
    H --> I[next value from organization counter]
    I --> J[Activity.record() appended]
    J --> K[Response 201]
```

**Key points:**
- Ticket `number` is sequential per organization, assigned under a row lock.
- Subject is required; description is optional.
- Category is optional but links to `TicketCategory`.

## 5. Notification Delivery Flow

```mermaid
flowchart TD
    A[Service creates Notification + Delivery row] --> B[manage.py dispatch_notifications runs]
    B --> C[Due deliveries: status=PENDING ∧ next_attempt_at ≤ now]
    C --> D[Per-channel delivery attempt]
    D -->|success| E[provider_status set, sent_at=now, status=SENT]
    D -->|failure| F[schedule_retry(error): exponential backoff]
    F -->|attempts < max_attempts| G[status=PENDING, next_attempt_at delayed]
    F -->|attempts ≥ max_attempts| H[status=FAILED]
    G --> C
    H -->|re-run command| I[may be re-processed if status changes]
```

**Key points:**
- Each notification has one delivery row per channel (idempotency via `unique_delivery_per_notification_channel`).
- Delivery is **out-of-band**: the service only creates the record; the dispatcher performs HTTP calls.
- Bounded retries with exponential backoff: delay = `min(30 × 2^(attempts-1), 3600)` seconds.
- `max_attempts` is configurable via `NOTIFICATION_MAX_ATTEMPTS` (default from settings).

## 6. API Request Flow

```mermaid
flowchart TD
    A[Client → GET /api/v1/organizations/] --> B[DRF Router]
    B --> C[OrganizationViewSet.list()]
    C --> D[permission_classes: [IsOrganizationMember]]
    D --> E[has_permission: check active membership ∧ session gate]
    E -->|pass| F[queryset filtered by organization]
    F --> G[serializer.data]
    G --> H[JSON response]
    E -->|deny| I[403 Forbidden]
```

**Key points:**
- API permissions reuse the same gate as HTML views (`decision()` from `apps/access/integration.py`).
- Scope codes: `HasPermission("project.update", scope="project")`.
- The API must never be the weaker door; the same `decision()` function is used.

## 7. Password Reset Flow

```mermaid
flowchart TD
    A[POST /password_reset/] --> B[password_reset_allowed(request, email)]
    B -->|consume_attempts under row lock| C[ThrottleCounter increment]
    C -->|within limit| D[EmailVerificationTokenGenerator.make_token(user)]
    D -->|single-use, 24h timeout| E[send_mail with reset link]
    E -->|email sent| F[User clicks link]
    F -->|uid + token| G[set_password(password)]
    G -->|user.save()| H[update_session_auth_hash called]
    H --> I[Session updated, user remains signed in]
```

**Key points:**
- The public response is identical whether the address exists or the request was allowed (bounds outbound mail and abuse).
- Tokens are bound to the account; a token for one user cannot verify another.
- Password change invalidates existing verification tokens.
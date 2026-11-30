# Sequence Diagrams

These diagrams illustrate important request/response and asynchronous interaction sequences.

## 1. Authentication Sequence

```mermaid
sequenceDiagram
    participant Client
    participant Django
    participant EmailBackend
    participant DB
    Participant Cache as ThrottleCounter
    
    Client->>Django: POST /accounts/login/ (email, password)
    Django->>EmailBackend: authenticate(request, email, password)
    EmailBackend->>ThrottleCounter: login_lockout_remaining(request, email)
    alt Within lockout
        ThrottleCounter-->>EmailCounter: locked_until > now
        EmailBackend-->>Client: None (same error as wrong password)
    else Not locked out
        EmailBackend->>DB: User.objects.get(email__iexact=email)
        alt User exists
            DB-->>EmailBackend: User instance
            EmailBackend->>User: user.check_password(password)
            alt Password matches
                User-->>EmailBackend: True
                EmailBackend->>ThrottleCounter: clear_login_failures(request, email)
                EmailBackend-->>Client: User (signed in)
            else Password mismatch
                EmailBackend->>ThrottleCounter: record_login_failure(request, email)
                ThrottleCounter-->>DB: increment failures
                EmailBackend-->>Client: None (same error as wrong password)
            end
        else User does not exist
            EmailBackend->>DB: set_password(password) [timing reduction]
            DB-->>EmailBackend: None
            EmailBackend->>ThrottleCounter: record_login_failure(request, email)
            ThrottleCounter-->>DB: increment failures
            EmailBackend-->>Client: None
        end
    end
```

## 2. Task Creation Sequence

```mermaid
sequenceDiagram
    participant Client
    participant Django
    participant TaskForm
    participant TaskSvc as services.create_task
    participant DB
    participant Activity
    
    Client->>Django: POST /tasks/ (title, project, team, assignee)
    Django->>TaskForm: form data, organization from middleware
    TaskForm->>TaskForm: full_clean() → clean()
    alt clean() fails
        TaskForm-->>Client: 400 ValidationError
    else clean() passes
        TaskForm->>TaskSvc: create_task(validated_data)
        TaskSvc->>DB: transaction.atomic()
        TaskSvc->>DB: Task.save(organization, project, team)
        TaskSvc->>DB: ProjectTeam.get_or_create(project, team)
        TaskSvc->>Activity: record_activity(task=task, verb="created")
        Activity->>DB: Activity row inserted
        TaskSvc->>DB: transaction.commit()
        TaskSvc-->>Client: 201 Created
    end
```

## 3. Ticket Number Assignment Sequence

```mermaid
sequenceDiagram
    participant Client
    participant Django
    participant TicketSvc as services.create_ticket
    participant DB
    
    Client->>Django: POST /tickets/ (subject, organization)
    Django->>TicketSvc: create_ticket(validated_data)
    TicketSvc->>DB: transaction.atomic() with row lock
    TicketSvc->>DB: SELECT MAX(number) FROM tickets WHERE organization=org FOR UPDATE
    DB-->>TicketSvc: current_max_number
    TicketSvc->>DB: Ticket(number=current_max+1, ...).save()
    DB-->>TicketSvc: Ticket instance
    TicketSvc->>DB: transaction.commit()
    TicketSvc-->>Client: 201 Created (number=#1, #2, etc.)
```

**Key point**: The sequential ticket number is assigned inside a transaction that holds a row lock on the organization, preventing gaps or duplicates under concurrency.

## 4. Notification Delivery (Async) Sequence

```mermaid
sequenceDiagram
    participant Service
    participant DB
    participant Dispatcher
    participant Provider
    
    Service->>DB: Notification + Delivery row created
    Note right of Service: dispatch_notifications cmd triggered (cron/timer)
    Dispatcher->>DB: SELECT deliveries WHERE status=PENDING ∧ next_attempt_at ≤ now FOR UPDATE
    DB-->>Dispatcher: due deliveries
    Dispatcher->>Provider: HTTP request (channel-specific)
    alt HTTP 200
        Provider-->>Dispatcher: delivery receipt
        Dispatcher->>DB: Delivery.status=SENT, sent_at=now
        Dispatcher->>DB: Notification.is_read logic (optional)
    else HTTP error [429/5xx]
        Dispatcher->>DB: Delivery.schedule_retry(error)
        DB-->>Dispatcher: attempts+, next_attempt_at delayed
        alt exhausted
            Dispatcher->>DB: Delivery.status=FAILED
        else not exhausted
            Dispatcher->>DB: Delivery.status=PENDING, next attempt later
        end
    end
```

**Key points**:
- The service only creates the `Notification` and `Delivery` rows; the dispatcher performs out-of-band HTTP calls.
- Bounded exponential backoff: `delay = min(30 × 2^(attempts-1), 3600)` seconds.
- Delivery becomes `FAILED` when `attempts >= max_attempts`.

## 5. Password Reset Sequence

```mermaid
sequenceDiagram
    participant Client
    participant Django
    participant EmailBackend
    participant DB
    Participant Tokens as TokenGenerator
    
    Client->>Django: POST /password_reset/ (email)
    EmailBackend->>ThrottleCounter: password_reset_allowed(request, email)
    alt Within limit
        EmailBackend->>DB: User.objects.get(email__iexact=email)
        alt User exists
            DB-->>EmailBackend: User instance
            Tokens->>Tokens: make_token(user) [PasswordResetTokenGenerator]
            EmailBackend->>DB: send_mail with reset link
            DB-->>EmailBackend: mail sent
            EmailBackend-->>Client: 200 (response identical whether address exists)
        else User does not exist
            EmailBackend->>DB: send_mail with reset link [still sent]
            DB-->>EmailBackend: mail sent
            EmailBackend-->>Client: 200 (response identical)
        end
    else Exceeded limit
        EmailBackend-->>Client: 200 (fail open; external limits still required)
    end
```

**Key points**:
- The public response is identical whether the address exists or the request was allowed (bounds outbound mail and abuse).
- Tokens are single-use, expire with 24-hour timeout, and are invalidated by password change.
- `update_session_auth_hash` called after password change so user remains signed in.

## 6. Organization Membership Acceptance Sequence

```mermaid
sequenceDiagram
    participant Invitee
    participant Application
    participant DB
    participant Invitation
    participant Membership
    
    Invitee->>Application: GET /accounts/accept-invite/?token=uuid
    Application->>DB: Invitation.objects.get(pk=token)
    DB-->>Application: invitation row (organization, email, role, expires_at, accepted_at=NULL)
    alt invitation actionable
        Invitee->>Application: credentials (email + password)
        Application->>DB: User.objects.select_for_update().get(pk=user_id)
        DB-->>Application: account row
        alt account.email matches invitation.email ∧ account.is_email_verified
            Application->>DB: transaction.atomic()
            Application->>DB: Membership.create(organization, user, role, legacy_role)
            Application->>DB: invitation.accepted_at = now; invitation.save()
            Application->>DB: transaction.commit()
            Application-->>Invitee: Dashboard redirect, signed in
        else email mismatch
            Application-->>Invitee: Error: invitation was issued to a different email
        else account not verified
            Application-->>Invitee: Error: Verify your email address before accepting
        end
    else invitation not actionable
        Application-->>Invitee: Error: This invitation is no longer valid
    end
```

**Key points**:
- Invitation acceptance requires: matching address, verified address, inviter still active and permitted.
- The invitation link is shared by the inviter, not delivered by the application; holding the token does not prove mailbox ownership.
- Authorization version is registered inside the membership transaction and assigned after commit.
- If the account is an external member, the invitation is not consumed and an error is raised.
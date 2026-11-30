# Database Schema

DeskFlow uses PostgreSQL 17 with UUIDv7 primary keys on all first-party models. The schema is designed for tenant isolation, auditability, and transactional integrity.

## Entity-Relationship Overview

```mermaid
erDiagram
    USER ||--|{ MEMBERSHIP : "user memberships"
    USER ||--|{ TEAM_MEMBERSHIP : "team memberships"
    USER ||--|{ PROJECT_MEMBERSHIP : "project memberships"
    USER ||--|{ ASSIGNED_TASKS : "task assignee"
    USER ||--|{ CREATED_TASKS : "tasks created by"
    USER ||--|{ REQUESTED_TICKETS : "tickets requested"
    USER ||--|{ NOTIFICATIONS : "notifications received"
    USER ||--|{ PUSH_SUBSCRIPTIONS : "push endpoints"
    USER ||--|{ TELEGRAM_LINK : "telegram link"
    USER ||--|{ WHATSAPP_LINK : "whatsapp link"
    
    ORGANIZATION ||--|{ MEMBERSHIPS : "organization members"
    ORGANIZATION ||--|{ INVITATIONS : "pending invitations"
    ORGANIZATION ||--|{ TASKS : "tasks"
    ORGANIZATION ||--|{ TICKETS : "tickets"
    ORGANIZATION ||--|{ NOTIFICATIONS : "organization notifications"
    ORGANIZATION ||--|{ TEAMS : "teams"
    ORGANIZATION ||--|{ PROJECTS : "projects"
    
    TEAM ||--|{ TEAM_MEMBERSHIPS : "team members"
    TEAM ||--|{ PROJECTS : "project-team links"
    
    PROJECT ||--|{ TASKS : "project tasks"
    PROJECT ||--|{ PROJECT_MEMBERSHIPS : "project members"
    PROJECT ||--|{ PROJECT_TEAM : "team association"
    PROJECT ||--|{ NOTIFICATIONS : "project notifications"
    
    TASK ||--|{ ACTIVITIES : "activity ledger"
    TASK ||--|{ NOTIFICATIONS : "task notifications"
    TASK ||--|{ COMMENTS : via Activity
    
    TICKET ||--|{ TICKET_CATEGORIES : "categories"
    TICKET ||--|{ ACTIVITIES : "activity ledger"
    TICKET ||--|{ NOTIFICATIONS : "ticket notifications"
    
    NOTIFICATION ||--|{ DELIVERIES : "per-channel delivery attempts"
    NOTIFICATION ||--|{ PUSH_SUBSCRIPTIONS : "user subscriptions"
    NOTIFICATION ||--|{ TELEGRAM_LINK : "telegram reference"
    NOTIFICATION ||--|{ WHATSAPP_LINK : "whatsapp reference"
    
    DELIVERY }|--|{ NOTIFICATION : "one notification " }
    
    ACL_ROLE ||--|{ ORG_MEMBERSHIPS : "organization roles"
    ACL_ROLE ||--|{ TEAM_MEMBERSHIPS : "team roles"
    ACL_ROLE ||--|{ PROJECT_MEMBERSHIPS : "project roles"
```

## Key Model Details

### Users (`auth_user` swap)
- `id`: UUIDv7 primary key
- `email`: unique, normalized to lowercase
- `is_email_verified`: derived from `email_verified_at is not None`
- `is_active`, `is_staff`, `is_superuser`
- `date_joined`

### Organizations
- `id`: UUIDv7
- `name`: not empty (CheckConstraint)
- `slug`: unique, auto-generated from name
- `is_active`
- `created_by`: FK to User, SET_NULL on delete
- `memberships`: one-to-many to Membership
- `invitations`: one-to-many to Invitation

### Membership (the tenancy link)
- `id`: UUIDv7
- `organization`: FK, CASCADE
- `user`: FK, CASCADE
- `membership_type`: INTERNAL / EXTERNAL (TextChoices)
- `legacy_role`: compatibility string, nullable
- `organization_role`: FK to access.Role, PROTECT
- `authorization_version`: PositiveIntegerField, default 0
- `is_active`: BooleanField, default True
- **Constraints**:
  - Unique together: (organization, user)
  - Internal must have role, external must not
  - legacy_role must be documented legacy value or NULL
  - Cross-check: organization_role belongs to same organization

### Teams
- `id`: UUIDv7
- `organization`: FK, CASCADE
- `name`: unique per organization
- `description`
- `created_by`: FK to User, SET_NULL
- `memberships`: one-to-many to TeamMembership

### TeamMembership
- `id`: UUIDv7
- `team`: FK, CASCADE
- `user`: FK, CASCADE
- `legacy_role`: "manager" / "member" / NULL
- `role`: FK to access.Role, PROTECT
- `is_active`: BooleanField, default True
- **Constraints**:
  - Unique together: (team, user)
  - Team members must be active internal organization members
  - Role must be active, team-scoped, owned by team's organization

### Projects
- `id`: UUIDv7
- `organization`: FK, CASCADE
- `name`: unique per organization
- `description`
- `status`: planned/active/on_hold/completed/archived
- `team`: FK to Team, NULLable (pre-Phase 4 rows)
- `start_date`: date, NULLable
- `due_date`: date, NULLable
- `created_by`: FK to User, SET_NULL
- `members`: ManyToMany through ProjectMembership

### ProjectMembership
- `id`: UUIDv7
- `project`: FK, CASCADE
- `user`: FK, CASCADE
- `legacy_role`: "lead" / "member" / NULL
- `role`: FK to access.Role, PROTECT
- `is_active`: BooleanField, default True
- **Constraints**:
  - Unique together: (project, user)
  - Role must be active, project-scoped, owned by project's organization

### Tasks
- `id`: UUIDv7
- `organization`: FK, CASCADE (denormalized from project)
- `project`: FK, CASCADE
- `team`: FK to Team, NULLable (pre-Phase 4; PROTECT on delete)
- `title`: not empty (CheckConstraint)
- `status`: backlog/todo/in_progress/blocked/in_review/done/cancelled (TextChoices)
- `priority`: low/medium/high/urgent (TextChoices)
- `assignee`: FK to User, SET_NULL
- `created_by`: FK to User, SET_NULL
- `due_date`: date, NULLable
- `completed_at`: datetime, NULLable
- `visibility`: internal/project/client (TextChoices, default internal)
- `published_at`: datetime, NULLable (Phase 5)
- `published_by`: FK to User, SET_NULL (Phase 5)
- `client_title`: charfield, blank (Phase 5)
- `client_summary`: textfield, default "" (Phase 5)
- **Constraints**:
  - Status validity CheckConstraint
  - Priority validity CheckConstraint
  - Title not empty CheckConstraint
  - Visibility validity CheckConstraint
  - Publication consistency: (visibility="client" ∧ published_at≠NULL ∧ client_title≠"") ∨ (visibility≠"client" ∧ published_at=NULL ∧ published_by=NULL)
  - Publication index on (visibility, published_at)

### ProjectTeam (many-to-many link)
- `id`: UUIDv7
- `project`: FK, CASCADE
- `team`: FK, CASCADE
- **Constraints**:
  - Unique together: (project, team)
  - Team must belong to same organization as project

### Tickets
- `id`: UUIDv7
- `organization`: FK, CASCADE
- `number`: PositiveIntegerField (sequential per organization)
- `subject`: charfield, max 200
- `description`: textfield, blank
- `category`: FK to TicketCategory, NULLable
- `status`: open/in_progress/waiting_on_requester/resolved/closed (TextChoices)
- `priority`: low/medium/high/urgent (TextChoices)
- `requester`: FK to User, CASCADE
- `assignee`: FK to User, NULLable
- **Constraints**:
  - Status validity CheckConstraint
  - Priority validity CheckConstraint

### TicketCategories
- `id`: UUIDv7
- `organization`: FK, CASCADE
- `name`: unique per organization
- `description`: charfield, max 255, blank

### Activity (append-only ledger)
- `id`: UUIDv7
- `actor`: FK to User, SET_NULL
- `organization`: FK to Organization, CASCADE
- `event_type`: task.assigned, task.status_changed, etc. (TextChoices)
- `title`: charfield, max 200
- `body`: charfield, max 500, blank
- `url`: charfield, max 300, blank
- `is_read`: BooleanField, default False
- `read_at`: datetime, NULLable
- `recipient`: FK to User, CASCADE (notification recipient)
- `task`: FK to Task, CASCADE
- `ticket`: FK to Ticket, CASCADE
- `object_type`: charfield, max 32, blank (Phase 5; "" = "no reference")
- `object_id`: UUID, NULLable (Phase 5)
- `payload_safe`: BooleanField, default True

### Notifications
- `id`: UUIDv7
- `recipient`: FK to User, CASCADE
- `actor`: FK to User, SET_NULL
- `organization`: FK to Organization, CASCADE
- `event_type`: event types (TextChoices)
- `audience`: internal/client (TextChoices, default internal) (Phase 5)
- `title`: charfield, max 200
- `body`: charfield, max 500, blank
- `url`: charfield, max 300, blank
- `is_read`: BooleanField, default False
- `read_at`: datetime, NULLable
- `task`: FK to Task, CASCADE
- `ticket`: FK to Ticket, CASCADE
- `object_type`: charfield, max 32, blank (Phase 5)
- `object_id`: UUID, NULLable (Phase 5)
- `payload_safe`: BooleanField, default True

### Deliveries (per-channel attempt)
- `id`: UUIDv7
- `notification`: FK, CASCADE
- `channel`: in_app/web_push/telegram/whatsapp (TextChoices)
- `status`: pending/sent/failed/skipped (TextChoices)
- `attempts`: PositiveSmallIntegerField, default 0
- `max_attempts`: PositiveSmallIntegerField (from settings)
- `last_error`: textfield, blank
- `next_attempt_at`: datetime
- `sent_at`: datetime, NULLable
- **Constraints**:
  - Unique together: (notification, channel)
  - Status validity CheckConstraint

### PushSubscription
- `id`: UUIDv7
- `user`: FK, CASCADE
- `endpoint`: URL, unique
- `p256dh`: charfield, max 200
- `auth`: charfield, max 100
- `user_agent`: charfield, max 255, blank
- `is_active`: BooleanField, default True
- `last_success_at`: datetime, NULLable

### TelegramLink
- `id`: UUIDv7
- `user`: OneToOne, CASCADE
- `chat_id`: charfield, max 64, unique
- `is_verified`: BooleanField, default False
- `verified_at`: datetime, NULLable

### WhatsAppLink
- `id`: UUIDv7
- `user`: OneToOne, CASCADE
- `phone_number`: charfield, max 20, unique
- `is_verified`: BooleanField, default False
- `verified_at`: datetime, NULLable
- `opted_in_at`: datetime, NULLable
- `opted_out_at`: datetime, NULLable

### TelegramLinkToken (single-use proof)
- `id`: UUIDv7
- `user`: FK, CASCADE
- `token_hash`: charfield, max 64, unique (SHA-256)
- `expires_at`: datetime
- `consumed_at`: datetime, NULLable

### WhatsAppVerification (pending challenge)
- `id`: UUIDv7
- `user`: FK, CASCADE
- `phone_number`: charfield, max 20
- `code_hash`: charfield, max 64
- `expires_at`: datetime
- `attempts`: PositiveSmallIntegerField, default 0
- `consumed_at`: datetime, NULLable
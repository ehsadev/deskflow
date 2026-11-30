# System Architecture

```mermaid
flowchart TD
    %% External entities
    User["Browser / API Client"]
    Proxy["Nginx / Reverse Proxy"]
    ASGI["Django ASGI Application"]
    Middleware["Authentication & Tenant Middleware")

    %% Core
    subgraph Django["Django Domains"]
        A["accounts"]
        B["organizations"]
        C["access"]
        D["teams"]
        E["projects"]
        F["tasks"]
        G["tickets"]
        H["activity"]
        I["dashboard"]
        J["api"]
        K["notifications"]
    end

    %% Infrastructure
    DB[(("PostgreSQL 17))
    Outbox[("Notification Outbox])
    Dispatcher["dispatch_notifications cmd]
    Providers["Push / Telegram / WhatsApp")

    %% Connections
    User -->|HTTP Request| Proxy
    Proxy -->|route| ASGI
    ASGI -->|process| Middleware
    Middleware -->|resolve org| Django
    
    Django -->|queries| DB
    Django -->|dispatch| Outbox
    Outbox -->|managed by| Dispatcher
    Dispatcher -->|HTTP calls| Providers
    
    %% Cross-app edges
    A -->|auth, sessions| B
    B -->|tenancy, membership| C
    C -->|role policies| D
    C -->|role policies| E
    D -->|team membership| E
    E -->|project context| F
    F -->|state machine| H
    G -->|ticket lifecycle| H
    H -->|audit trail| I
    I -->|aggregates| J
    J -->|DRF contract| User
    K -->|events, deliveries| Providers
    K -->|records| DB
```

## Subgraphs explained

- **accounts** (User, authentication, sessions, credentials)
- **organizations** (Tenancy, membership, roles, invitations)
- **access** (Permission catalog, role templates, Shadow Mode evidence)
- **teams** (Team membership, team-scoped roles)
- **projects** (Project lifecycle, project membership)
- **tasks** (Task state machine, transactional services)
- **tickets** (Help desk lifecycle, sequential numbering)
- **activity** (Append-only activity ledger, comments)
- **dashboard** (Read-only aggregation views)
- **api** (DRF serializers, viewsets, permissions, pagination)
- **notifications** (Events, preferences, providers, dispatcher)

## Data flow

1. **HTTP request** enters through the reverse proxy, reaches the ASGI application.
2. **Tenant middleware** resolves the active organization from the session, attaches `request.organization`.
3. **Views** are wrapped by `organization_required`; all queries are filtered by `request.organization`.
4. **Domain services** (in `services.py`) mutate state transactionally, record activity, and trigger notifications via `notifications.events`.
5. **Notification dispatcher** (`manage.py dispatch_notifications`) processes pending deliveries with bounded retries and exponential backoff.
6. **REST API** reuses the same permission model and organization scoping as the web UI.
7. **Responses** flow back through the middleware and are rendered as server-sent HTML or JSON.
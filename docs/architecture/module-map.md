# Module Interaction Map

This diagram shows how DeskFlow's internal modules communicate. Arrows indicate direct imports or data flow; the thickness represents frequency of interaction.

```mermaid
flowchart LR
    %% Nodes
    config["config/"] 
    accounts["apps/accounts/"]
    organizations["apps/organizations/"]
    access["apps/access/"]
    teams["apps/teams/"]
    projects["apps/projects/"]
    tasks["apps/tasks/"]
    activity["apps/activity/"]
    tickets["apps/tickets/"]
    notifications["apps/notifications/"]
    dashboard["apps/dashboard/"]
    api["apps/api/"]

    %% Edges - direct dependencies
    config --> accounts
    config --> organizations
    config --> teams
    config --> projects
    config --> tasks
    config --> activity
    config --> tickets
    config --> notifications
    config --> dashboard
    config --> api

    accounts --> organizations
    accounts --> access
    
    organizations --> access
    organizations --> teams
    organizations --> projects
    
    teams --> projects
    projects --> tasks
    tickets --> tasks
    
    tasks --> activity
    tickets --> activity
    activity --> notifications
    
    notifications --> dashboard
    api --> tasks
    api --> tickets
    api --> notifications
    api --> organizations
    api --> teams
    api --> projects

    %% Style notes
    classDef primary fill:#e3f2fd,stroke:#1976d2,stroke-width:2px;
    classDef secondary fill:#f3e5f5,stroke:#7b1fa2,stroke-width:2px;
    class config primary
    class accounts secondary
    class organizations secondary
    class access secondary
    class teams secondary
    class projects secondary
    class tasks secondary
    class activity secondary
    class tickets secondary
    class notifications secondary
    class dashboard secondary
    class api secondary
```

## Communication Patterns

| From → To | Mechanism | Frequency |
|---|---|---|
| `organizations → access` | `organization_role` FK, permission checks | Frequent (every request) |
| `tasks → activity` | `record_activity()` calls | Frequent (every state change) |
| `tickets → activity` | `record_activity()` calls | Frequent (every state change) |
| `activity → notifications` | `Notification.objects.create()` | Moderate (on significant events) |
| `notifications → dashboard` | Aggregation queries via `visible_activities` | Moderate (dashboard page loads) |
| `api → all` | DRF viewsets call same services/permissions | Frequent (every API request) |
| `dashboard → tasks/tickets` | `visible_tasks()`, `visible_activities()` | Moderate (dashboard rendering) |
| `notifications → providers` | Dispatcher HTTP calls (out-of-band) | Low (scheduled command) |
# PHASE 16 — Custom Django administration

**Status:** `IN_PROGRESS`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

Make the admin usable for operational work — finding a record, seeing its
relationships, and not accidentally corrupting history.

## Implemented

| Model | Administration |
|---|---|
| `User` | Re-declared fieldsets/add form for the email-based model; filters on staff/superuser/active; read-only `date_joined`, `last_login` |
| `Organization` | Slug prepopulation, search, membership inline |
| `Membership` | Role/active filters, autocomplete user and organization |
| `Invitation` | Token and timestamps read-only, `invited_by` excluded (it is not editable meaningfully) |
| `Team` / `TeamMembership` | Inline members, role filters |
| `Project` / `ProjectMembership` | Status filters, inline members |
| `Task` | Status/priority filters, `date_hierarchy`, `list_select_related`, autocomplete, `completed_at` read-only |
| `Ticket` / `TicketCategory` | Number and timestamps read-only, status filters, autocomplete |
| `Activity` | **Fully read-only**: `has_add_permission` and `has_change_permission` both return False |
| `Notification` | Delivery inline (read-only children), event/read filters |
| `NotificationDelivery` | Channel/status filters for diagnosing delivery |
| `NotificationPreference`, `PushSubscription`, `TelegramLink`, `WhatsAppLink` | Filters and search; used to activate integrations |

## Why the activity ledger is read-only

An audit trail that admins can edit is not an audit trail. Disabling add and
change is a small, concrete guarantee.

## Verification

- `manage.py check` passes with all admin registrations.
- The admin URL resolves at `/admin/` and requires `is_staff` (Django default);
  anonymous access redirects to the admin login.
- No admin page has been clicked through in a browser. **This is unverified UI.**

## What is missing

- Custom dashboard pages with operational aggregates.
- Report pages or exports.
- Help/documentation pages inside the admin.
- The brief mentioned "embedded local video where appropriate"; nothing was
  built, because no concrete need was established and it would add media
  handling to the admin for no verified benefit.

## Limitations

- Bulk actions are limited to Django's defaults (mostly delete), which is
  deliberately conservative but not a considered workflow.
- No audit of admin changes beyond `django_admin_log`.

## Next phase

17 — Advanced testing and performance.

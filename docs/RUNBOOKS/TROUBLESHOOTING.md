# Runbook — troubleshooting

## Startup

### `failed to connect to the docker API at npipe://…` / `docker: error during connect`
Docker Desktop is not running. Start it and wait until `docker info` succeeds.

### `Bind for 127.0.0.1:5433 failed: port is already allocated`
Another container or process holds the port.

```bash
netstat -ano | grep ":5433"
docker ps --format '{{.Names}}\t{{.Ports}}'
```

Either stop the owner (only if you own it) or move DeskFlow:
change `POSTGRES_HOST_PORT` **and** `DATABASE_URL` together, then
`docker compose down && docker compose up -d`.

> On this machine port **5432** already belongs to an unrelated PostgreSQL.
> That is why DeskFlow uses 5433. Do not stop it.

### `DJANGO_SECRET_KEY is not set`
`.env` is missing or has an empty value. Copy `.env.example` and generate a key
with `get_random_secret_key()`.

### `django.db.utils.OperationalError: connection refused`
The container is not healthy yet. `docker inspect --format '{{.State.Health.Status}}' deskflow-db`
should report `healthy` before `migrate` or `runserver`.

## Migrations

### `makemigrations` says "No changes detected" although models changed
Apps without an existing `migrations/` package must be named explicitly:

```bash
python manage.py makemigrations accounts organizations teams projects activity tasks tickets notifications
```

### `models.E034: index name cannot be longer than 30 characters`
PostgreSQL identifiers are limited to 63 bytes and Django warns at 30. Rename the
index to a shorter, still-descriptive name, then regenerate the migration.

### `relation "…" does not exist` after a restore
The dump came from a different migration revision. Restore a matching dump rather
than editing migrations.

## Runtime

### 403 on every page after login
The user has no active organization membership, or the organization is inactive.
`organization_required` raises `PermissionDenied` in that case. Create an
organization or accept an invitation.

### 404 on a task or ticket that exists
That object belongs to another organization. This is the isolation working as
designed; check which organization is active in the top bar.

### 403 on "New team" / "New project"
The role is `member`. Those actions require `admin`.

### Notifications stay `pending`
Run the dispatcher:

```bash
python manage.py dispatch_notifications
```

`skipped` means the provider is not configured (no token/keys) or the recipient
has no verified destination — see `docs/NOTIFICATIONS.md`.

### Telegram delivery `failed` with 403
The user blocked the bot. The link is marked unverified and delivery is not
retried. The user must start the bot again.

## Tests

### Tests fail with `database "test_<name>" already exists`
A previous run was interrupted. Either drop it manually or add
`--noinput` and re-run; Django normally reuses and destroys it.

```bash
docker compose exec -T db psql -U deskflow -d postgres -c 'DROP DATABASE IF EXISTS test_deskflow;'
```

### Tests are slow
They run against real PostgreSQL. 114 tests take roughly 90 seconds. Do not
switch to SQLite to speed them up: the constraints and locks under test do not
exist there.

## Logs

```bash
tail -50 uvicorn-check.log          # if started with output redirection
docker compose logs --tail=100 db
```

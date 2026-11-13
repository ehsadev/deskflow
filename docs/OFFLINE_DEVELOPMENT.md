# Offline development

DeskFlow must remain workable when the internet is unavailable for an extended
period. This document describes what can be prepared **in advance**, and what
degrades gracefully when it cannot be.

Nothing here claims that external services work offline. Telegram, WhatsApp, and
Web Push all require internet and valid credentials; without them deliveries are
recorded as `SKIPPED` and business operations continue unaffected.

## What works offline

| Capability | Offline behaviour |
|---|---|
| Django application | Full functionality |
| PostgreSQL | Local container |
| Tasks, tickets, projects, teams | Full functionality |
| In-app notifications | Full functionality |
| Activity history, dashboards | Full functionality |
| REST API | Full functionality |
| Web Push / Telegram / WhatsApp | `SKIPPED` when unconfigured; if configured, attempts fail and retry with backoff, ending `FAILED`; rows retained |
| `pip install` | Only from a prepared wheelhouse |

## 1. Python dependencies

Create the wheelhouse on a machine with network access, for the exact platform
and Python version:

```bash
./scripts/export_offline_bundle.sh
# → offline/wheels/*.whl, offline/checksums/wheels.sha256, offline/requirements/
```

Offline install:

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install --no-index --find-links offline/wheels -r requirements/base.txt
```

Verify integrity before installing:

```bash
cd offline/wheels && sha256sum -c ../checksums/wheels.sha256
```

The wheelhouse is platform-specific (`win_amd64` wheels are not usable on Linux).
Generate a wheelhouse per target platform.

## 2. Docker images

```bash
docker pull postgres:17-alpine
./scripts/export_offline_bundle.sh          # also saves the image tar
# → offline/docker-images/postgres-17-alpine.tar
```

Offline import:

```bash
docker load -i offline/docker-images/postgres-17-alpine.tar
docker image ls | grep postgres
```

Docker Desktop must be installed and its daemon running; the image archive only
removes the need to reach a registry.

## 3. Database backup and restore

There is **no `psql` or `pg_dump` on the host PATH** in this environment, so all
database tooling goes through the container:

```bash
./scripts/backup_db.sh                 # → offline/backups/deskflow-<timestamp>.dump
./scripts/restore_db.sh <file.dump>    # destructive: drops and recreates objects
```

Both use `docker compose exec` and the credentials from `.env`. Details:
`RUNBOOKS/DATABASE_BACKUP.md`, `RUNBOOKS/DATABASE_RESTORE.md`.

Backups are git-ignored. They contain user data and must be handled accordingly.

## 4. Dependency inventory

`requirements/base.txt` pins exact versions; that file *is* the inventory.

| Package | Version | Why |
|---|---|---|
| Django | 6.1.3 | Framework |
| djangorestframework | 3.18.3 | API |
| psycopg[binary] | 3.3.9 | PostgreSQL driver (psycopg 3) |
| django-environ | 0.14.0 | Environment configuration |
| uvicorn[standard] | 0.54.0 | ASGI server |
| pywebpush | 2.5.0 | Web Push payload encryption + VAPID signing |
| py-vapid | 1.9.6 | VAPID key generation and JWT signing |
| http-ece | 1.2.1 | RFC 8188 content encoding |
| cryptography | 50.0.2 | Elliptic-curve primitives (binary wheel) |
| requests | 2.34.2 | HTTP transport used by `pywebpush` |
| aiohttp | 3.14.5 | Declared by `pywebpush`; not used on our code path |

Transitive packages pulled in by the above (not pinned individually): `cffi`,
`pycparser`, `certifi`, `charset-normalizer`, `urllib3`, `multidict`, `yarl`,
`frozenlist`, `aiosignal`, `attrs`, `propcache`, `aiohappyeyeballs`.

`cryptography` and `cffi` are compiled wheels. A wheelhouse must be generated on
the same OS and architecture as the offline machine.

### Web Push offline

With VAPID keys present and a user subscribed, the dispatcher will try to reach
the browser's push service, fail with a connection error, and schedule retries
until the delivery becomes `FAILED`. Nothing is lost: the notification and its
delivery rows stay queryable. With no keys the delivery is `SKIPPED` immediately,
which is the quieter and preferable default for a machine that is offline.

Generate keys offline at any time — no network is needed:

```bash
python manage.py generate_vapid_keys --write-env .env
```

## 5. Environment variables

`.env.example` is the complete, documented list. An offline environment needs the
same variables; only the values differ. `DJANGO_SECRET_KEY` can be generated
locally with `get_random_secret_key()` — no network required.

## 6. Migration recovery

If a migration is interrupted or a database is restored from an older dump:

```bash
python manage.py showmigrations
python manage.py migrate --plan
python manage.py migrate
```

If the schema and migration table disagree after a manual restore, restore a
dump taken at a known revision rather than hand-editing `django_migrations`.
Never edit an applied migration file.

## 7. Offline checklist

- [ ] Wheelhouse generated for the target platform and checksummed
- [ ] `postgres:17-alpine` exported to a tar file
- [ ] A recent `.dump` exists and has been restored once successfully
- [ ] `.env` present with a locally generated secret key
- [ ] Virtual environment created from the wheelhouse, `pip install --no-index` succeeds
- [ ] `manage.py check` and the test suite pass offline
- [ ] Dispatcher behaviour confirmed: external deliveries `SKIPPED`, nothing lost

## What cannot be prepared offline

- New packages not already in the wheelhouse.
- Docker base images not already exported.
- Telegram/WhatsApp/Web Push credentials and live connectivity.
- Python security advisories and updates.

Record the date of the last successful bundle creation so staleness is visible.

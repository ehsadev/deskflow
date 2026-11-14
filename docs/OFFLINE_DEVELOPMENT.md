# Offline development

DeskFlow must remain workable when the internet is unavailable for an extended
period. This document describes what can be prepared **in advance**, what was
actually verified, and what degrades gracefully when it cannot be prepared.

> **Verification status.** The bundle workflow was executed on Windows 11
> x86_64 with Python 3.13.7, PostgreSQL 17.11 (`postgres:17-alpine`) and Docker
> 29.9.3: wheels built, checksums verified, `pip install --no-index` succeeded in
> a fresh virtualenv, the image archive loaded with the same image id, and
> backup/restore was rehearsed against isolated databases. The Linux/macOS
> commands are the same but have **not** been executed here; a bundle must be
> generated on each target platform (see §2).

Nothing here claims that external services work offline. Telegram, WhatsApp, and
Web Push all require internet and valid credentials; without them deliveries are
recorded as `SKIPPED` and business operations continue unaffected.

## What works offline

| Capability | Offline behaviour |
|---|---|
| Django application | Full functionality |
| PostgreSQL | Local container from the exported image |
| Tasks, tickets, projects, teams | Full functionality |
| In-app notifications | Full functionality |
| Activity history, dashboards | Full functionality |
| REST API | Full functionality |
| Web Push / Telegram / WhatsApp | `SKIPPED` when unconfigured; if configured, attempts fail and retry with backoff, ending `FAILED`; rows retained |
| `pip install` | Only from the prepared wheelhouse |

## 1. Build a bundle (connected machine)

Requirements on the build machine:

- The **same OS and CPU architecture** as the offline target, and the **same
  Python minor version** (3.13). Wheels are not portable across these.
- Python with `pip`, plus the build toolchain needed to build any dependency
  that upstream ships only as a source distribution. On this project that is
  `http_ece`; `pip wheel` builds it once, so the offline machine needs no
  compiler.
- Docker with a running daemon (to pull and save the image).
- `sha256sum` (coreutils; present in Git Bash and Linux).

```bash
./scripts/export_offline_bundle.sh          # runtime dependencies
./scripts/export_offline_bundle.sh --dev    # runtime + ruff
```

The script:

1. builds **wheels** (not sdists) with `pip wheel` into `offline/wheels/`;
2. pulls `postgres:17-alpine` and saves it to
   `offline/docker-images/postgres-17-alpine.tar`;
3. copies `requirements/base.txt` and records Python, platform, pip and creation
   time under `offline/requirements/`;
4. writes `offline/checksums/wheels.sha256` and `docker-images.sha256`.

It fails with a non-zero exit code if Docker is unavailable, no wheels are
produced, the image archive is empty, or `sha256sum` is missing. Re-running is
safe: existing wheels are replaced, and any non-wheel file left from an older
bundle is moved to `offline/requirements/sdists/` (kept, not deleted) so the
wheelhouse stays clean.

Expected layout:

```
offline/
├── wheels/                 37 wheels for this platform/Python
├── docker-images/          postgres-17-alpine.tar (~113 MB)
├── checksums/              wheels.sha256, docker-images.sha256
├── requirements/           base.txt, python-version.txt, platform.txt,
│                           pip-version.txt, bundle-created-at.txt, sdists/
├── backups/                *.dump (user data, never committed)
└── logs/                   local test logs (ignored)
```

## 2. Bundles for different platforms

A wheel filename encodes its compatibility. This bundle contains, for example,
`psycopg_binary-3.3.9-cp313-cp313-win_amd64.whl`; a Linux host needs a
`manylinux…x86_64` wheel instead. A Windows wheelhouse cannot satisfy a Linux
install, and cp312 wheels cannot satisfy cp313.

Therefore:

- Generate one bundle **per target OS/architecture/Python minor** on a machine
  that matches it, e.g. on the Linux host itself (with network), or in a
  matching container/VM.
- Keep the resulting `offline/` directories separate; the platform is recorded
  in `offline/requirements/platform.txt`.
- `pip download --platform … --python-version … --only-binary=:all:` can
  cross-download wheels, but it is not wired into the script and was not tested
  here. Do not assume a cross-built bundle works without testing it on the
  target.

Supported by the project: Python 3.12–3.15 (3.13 tested), PostgreSQL 15+ (17
verified). Python 3.13.7 on `win_amd64` is the only combination verified
end-to-end.

## 3. Transfer the bundle

Copy the whole `offline/` directory (or an archive of it) to the disconnected
machine. Exclude `offline/backups/` and `offline/logs/` unless you intentionally
want to move data.

```bash
tar -czf deskflow-offline-win64-py313.tar.gz offline/ \
  --exclude='offline/backups/*' --exclude='offline/logs/*'
```

After copying, verify checksums **on the target** before installing anything.

## 4. Verify the bundle

```bash
./scripts/verify_offline_bundle.sh
./scripts/verify_offline_bundle.sh --checksums-only   # before a venv exists
```

`--checksums-only` skips the pip resolution step, so it works on a fresh
machine; the setup script runs it before touching Docker or installing
anything, then runs the full check once a virtual environment exists.

It checks:

- at least one wheel exists;
- wheel and image checksums match the manifests;
- the PostgreSQL archive is present and non-empty;
- `offline/requirements/base.txt` still matches `requirements/base.txt`;
- `pip install --dry-run --no-index --find-links offline/wheels` can resolve
  the pinned requirements — the check that catches a missing or unusable wheel.

Any failure exits non-zero with a reason. Manual equivalents:

```bash
( cd offline/wheels && sha256sum -c ../checksums/wheels.sha256 )
( cd offline/docker-images && sha256sum -c ../checksums/docker-images.sha256 )
.venv/Scripts/python.exe -m pip install --dry-run --no-index \
  --find-links offline/wheels -r offline/requirements/base.txt
```

## 5. Install Python dependencies offline

```bash
python -m venv .venv
# Windows
.venv/Scripts/python.exe -m pip install --no-index --find-links offline/wheels \
  -r offline/requirements/base.txt
# Linux/macOS
.venv/bin/python -m pip install --no-index --find-links offline/wheels \
  -r offline/requirements/base.txt
```

Every runtime dependency is a wheel in the bundle, so no compiler, setuptools
download, or network access is required. `--no-index` makes pip fail rather than
silently reach the internet.

Or use the bootstrap script, which does the same plus PostgreSQL, `.env`,
migrations and checks:

```bash
OFFLINE=1 ./scripts/setup_local.sh
```

In offline mode the script now verifies the bundle's checksums **first**, then
ensures `postgres:17-alpine` is present — loading the bundled archive only when
`docker image inspect` says it is missing — and only then starts Compose with
`--pull never`. A missing, empty, or unreadable archive fails before the
database is touched; there is no fallback registry pull.

## 6. Load the PostgreSQL image offline

`setup_local.sh` does this automatically in offline mode; the manual steps are:

```bash
docker load -i offline/docker-images/postgres-17-alpine.tar
docker image inspect postgres:17-alpine --format '{{.Id}}'
```

The archive was saved from `postgres:17-alpine`, which is exactly the tag in
`compose.yaml`; after loading, `docker compose up -d` uses it without contacting
a registry. Docker Desktop/Engine must be installed and running — the archive
removes the registry dependency, not the container runtime.

Compatibility assumptions: the archive is a Linux/amd64 image (Docker reports
`linux/x86_64` here). Loading it requires a Docker engine that can run Linux
containers; native Windows containers cannot run it.

## 7. Configure and start DeskFlow

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(64))"   # paste into DJANGO_SECRET_KEY
docker compose up -d
.venv/Scripts/python.exe manage.py migrate
.venv/Scripts/python.exe manage.py runserver 8000
```

The database is published on `127.0.0.1:5433`. Keep that port: 5432 belongs to
an unrelated instance on the development machine.

For an offline machine, deliberately leave the external integrations empty
(they then report `SKIPPED`):

```env
TELEGRAM_BOT_TOKEN=
WHATSAPP_PHONE_NUMBER_ID=
WHATSAPP_ACCESS_TOKEN=
WHATSAPP_VERIFY_TOKEN=
WEBPUSH_VAPID_PUBLIC_KEY=
WEBPUSH_VAPID_PRIVATE_KEY=
```

`SITE_BASE_URL` can stay `http://localhost:8000` for local use. Email is printed
to the console in development (`EMAIL_BACKEND` is the console backend), so
password reset and verification links appear in the server output; no SMTP relay
is needed offline.

## 8. Migrations and tests offline

```bash
.venv/Scripts/python.exe manage.py check
.venv/Scripts/python.exe manage.py migrate
.venv/Scripts/python.exe manage.py makemigrations --check --dry-run
.venv/Scripts/python.exe manage.py test tests
.venv/Scripts/python.exe -m ruff format --check .    # only with --dev bundle
```

Tests use PostgreSQL and create/destroy a test database inside the running
container; no network is needed. The suite was run from a wheelhouse-only
virtualenv during verification (§11).

## 9. Backup and restore

Both scripts run `pg_dump`/`pg_restore` **inside** the container, because the
host has no PostgreSQL client binaries.

```bash
./scripts/backup_db.sh
# → offline/backups/deskflow-YYYYmmdd-HHMMSS.dump (custom format)
```

The backup script refuses to report success for an empty or unreadable archive:
it runs `pg_restore --list` against the new file and exits non-zero if that
fails.

Restore is destructive and requires explicit confirmation:

```bash
./scripts/restore_db.sh offline/backups/<file>.dump --yes
```

### Safe restore rehearsal (never against the development database)

Both scripts accept `--database NAME`, and the name is restricted to letters,
digits and underscores. Rehearse in two scratch databases:

```bash
docker compose exec -T db createdb -U deskflow deskflow_restore_src
docker compose exec -T db createdb -U deskflow deskflow_restore_dst

# put something recognisable in the source (or use a real backup)
docker compose exec -T db psql -U deskflow -d deskflow_restore_src \
  -c "CREATE TABLE probe (note text); INSERT INTO probe VALUES ('ok');"

./scripts/backup_db.sh --database deskflow_restore_src
./scripts/restore_db.sh offline/backups/<new>.dump --yes \
  --database deskflow_restore_dst

docker compose exec -T db psql -tAc "SELECT note FROM probe" \
  -U deskflow -d deskflow_restore_dst          # → ok

docker compose exec -T db dropdb -U deskflow deskflow_restore_src
docker compose exec -T db dropdb -U deskflow deskflow_restore_dst
```

The restore script refuses to run without `--yes`, refuses a missing dump, and
refuses a target database that does not exist (so a typo cannot create or
overwrite the wrong database). It never touches the configured development
database unless you omit `--database`.

Backups contain user data: they are git-ignored and must not be committed or
shared casually. `RUNBOOKS/DATABASE_BACKUP.md` and
`RUNBOOKS/DATABASE_RESTORE.md` cover the operational details.

## 10. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Could not find a version that satisfies the requirement setuptools>=…` during offline install | The wheelhouse contains a source distribution (older bundles used `pip download`) | Regenerate with the current `export_offline_bundle.sh`; it builds wheels and moves sdists to `offline/requirements/sdists/` |
| `No matching distribution found` for a `…win_amd64.whl` requirement on Linux | Bundle built for a different platform | Generate the bundle on the target platform (§2) |
| `ERROR: Wheel … is not supported on this platform` | Python minor version or architecture mismatch | Use Python 3.13.x matching the bundle, or rebuild |
| `sha256sum: WARNING: 1 computed checksum did NOT match` | Transfer corruption or edited artifact | Re-copy the bundle; do not install from a failed checksum |
| `error: the Docker daemon is not running` | Docker Desktop stopped | Start it and re-run |
| `port is already allocated` on 5433 | Another PostgreSQL or a second checkout | Stop the conflicting container/process; do not move to 5432 (owned by another project) |
| `pg_restore: error: could not open input file "-"` | `pg_restore` reads stdin when given no filename | Run `pg_restore --list < file.dump`, without the `-` (scripts already do) |
| Docker Compose warns `The "…" variable is not set` | Compose interpolates `$` inside `.env` values | Escape `$` as `$$` (or avoid `$`) in values such as passwords |
| `database "…" does not exist` from the restore script | The isolated target was not created | `docker compose exec -T db createdb -U deskflow <name>` |
| Tests fail to create the test database | PostgreSQL container not healthy | `docker compose ps`, then `docker compose logs db` |

## 11. Verification record

Executed on 2026-11-14/15 (Windows 11, Python 3.13.7, Docker 29.9.3,
PostgreSQL 17.11):

| Check | Result |
|---|---|
| `./scripts/export_offline_bundle.sh` | 37 wheels + 113 MB image archive |
| `./scripts/verify_offline_bundle.sh` | exit 0: checksums, snapshot and offline resolution OK |
| Fresh venv `pip install --no-index` | 37 packages installed, no network, no build tooling |
| `manage.py check` from that venv | no issues |
| `manage.py test tests.test_security` from that venv | 17 tests, OK |
| `docker load -i …tar` | image id unchanged (`sha256:d3244e…`) |
| `backup_db.sh` | valid custom-format dump, `pg_restore --list` OK |
| `backup_db.sh --database …` + `restore_db.sh --database …` | row restored into an isolated database; source and target dropped afterwards |
| `restore_db.sh` without `--yes` | exit 2, nothing changed |
| `VENV_DIR=/tmp/… OFFLINE=1 ./scripts/setup_local.sh` | fresh venv from the wheelhouse, checks and migrations OK |

Not verified: a Linux/macOS bundle, a real disconnected machine, Docker image
loading on another engine version, and restoring a production-sized dump.

## 12. Offline checklist

- [ ] Wheelhouse generated for the target platform, Python version and architecture
- [ ] `verify_offline_bundle.sh` exits 0 on the target
- [ ] `postgres:17-alpine` archive loaded; `docker compose up -d` healthy
- [ ] `.env` present with a locally generated secret key; external providers empty
- [ ] Virtualenv created from the wheelhouse; `pip install --no-index` succeeds
- [ ] `manage.py check`, `migrate` and the full test suite pass offline
- [ ] A backup was restored into an isolated database and the data checked
- [ ] Dispatcher behaviour confirmed: external deliveries `SKIPPED`, nothing lost
- [ ] Bundle creation date recorded (`offline/requirements/bundle-created-at.txt`)

## What cannot be prepared offline

- New packages not already in the wheelhouse.
- Docker base images not already exported.
- Telegram/WhatsApp/Web Push credentials and live connectivity.
- SMTP delivery (development prints mail to the console).
- Python security advisories and updates.

Record the date of the last successful bundle creation so staleness is visible.

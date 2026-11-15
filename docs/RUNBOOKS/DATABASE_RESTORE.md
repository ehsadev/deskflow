# Runbook — database restore

> **Destructive.** A restore replaces existing objects. It cannot be undone
> except from another backup. Do not run it against a database you did not
> intend to overwrite.

## 1. Stop writers

Stop the application with the process supervisor, not a broad pattern match:

```bash
sudo systemctl stop deskflow
# or, for a foreground process you started yourself:
kill "$DESKFLOW_PID"
```

Do not use `pkill -f`/`killall`: a pattern can match unrelated processes or the
shell running the command. Anything still connected during a `--clean` restore
can hold locks or write between steps.

## 2. Take a safety backup first

```bash
./scripts/backup_db.sh
```

Even a restore of a known-good dump should be reversible.

## 3. Inspect the dump

```bash
docker compose exec -T db pg_restore --list < offline/backups/<file>.dump | head -40
```

Check the archive version and that the tables you expect are present.

## 4. Restore

```bash
./scripts/restore_db.sh offline/backups/<file>.dump --yes
```

The script runs, inside the container:

```bash
pg_restore --clean --if-exists --no-owner \
  -U "$POSTGRES_USER" -d "$POSTGRES_DB" < <file>
```

- `--clean --if-exists` drops existing objects before recreating them.
- `--no-owner` avoids failures when role names differ between environments.

## 5. Verify

```bash
.venv/Scripts/python.exe manage.py showmigrations
.venv/Scripts/python.exe manage.py migrate --plan     # must be empty
.venv/Scripts/python.exe manage.py check
curl -s http://127.0.0.1:8000/healthz/
```

Spot-check data in the shell:

```bash
.venv/Scripts/python.exe manage.py shell -c \
  "from apps.tasks.models import Task; print(Task.objects.count())"
```

## 6. Resume service

Restart the application and sign in as a known user to confirm sessions and
permissions behave. Check `/healthz/live/` (process) and `/healthz/` (database)
separately, then open the public homepage.

## 7. Rehearsal record

A local rehearsal was completed on **2026-11-15** using PostgreSQL 17 in the
project container and the scripts in `scripts/`:

- Dump: 133,978 bytes, SHA-256
  `5f297e80b03af85733a1e0da88f28132e97badfe8533b11db3c0eb6dc12306e7`;
  `pg_restore --list` succeeded.
- Restored into `deskflow_restore_rehearsal_20261115`; restore took about one
  second.
- `manage.py migrate --check` exited 0, `manage.py check` was clean, counts
  matched (1 user, 1 organization, 1 membership, 0 tasks, 0 tickets), and
  `/healthz/` plus `/` returned 200.
- The rehearsal database and dump were deleted; the source database was not
  modified.

This is local evidence only. It does not establish production-scale recovery
time, off-host backup retention, or encryption at rest.

## If the restore fails partway

1. Do not attempt to "fix" the schema by hand.
2. Drop and recreate the database, then restore again from a dump known to match
   a migration revision:

```bash
docker compose exec -T db dropdb -U deskflow deskflow
docker compose exec -T db createdb -U deskflow deskflow
./scripts/restore_db.sh <file.dump> --yes
```

3. If no clean dump exists, recreate the schema from migrations and accept the
   data loss explicitly — after telling whoever owns the data.

## Related

- `RUNBOOKS/DATABASE_BACKUP.md`
- `docs/OFFLINE_DEVELOPMENT.md`

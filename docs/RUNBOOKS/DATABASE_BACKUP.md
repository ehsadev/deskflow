# Runbook — database backup

There is no `pg_dump` on the host PATH, so backups run **inside** the PostgreSQL
container. Database credentials come from `.env` via `docker compose`.

## Standard backup

```bash
./scripts/backup_db.sh
# → offline/backups/deskflow-YYYYmmdd-HHMMSS.dump
```

Equivalent manual command:

```bash
mkdir -p offline/backups
docker compose exec -T db pg_dump \
  -U "${POSTGRES_USER:-deskflow}" \
  -d "${POSTGRES_DB:-deskflow}" \
  -Fc > "offline/backups/deskflow-$(date +%Y%m%d-%H%M%S).dump"
```

`-Fc` is the custom format: compressed, and restorable selectively with
`pg_restore`. `-T` disables TTY allocation so the stream is binary-safe.

## Verify the backup is not empty or truncated

```bash
ls -lh offline/backups/
docker compose exec -T db pg_restore --list < <file.dump> | head
```

A size of a few kilobytes is normal for an empty database; a zero-byte file is a
failed backup.

## Contents and handling

Backups contain user data, emails, and activity history.

- `offline/backups/` is git-ignored.
- Do not copy dumps into chat, tickets, or shared drives.
- Store them encrypted if they leave the machine.

## Restore rehearsal

A backup is unproven until restored. A local PostgreSQL 17 rehearsal completed
on **2026-11-15** (133,978-byte dump, restore into a disposable database,
migrations clean, counts matched, health/homepage 200). The exact evidence is in
`RUNBOOKS/DATABASE_RESTORE.md`. Rehearse again on the target host before relying
on backups there.

Rehearse with `RUNBOOKS/DATABASE_RESTORE.md` against a scratch database, for
example:

```bash
docker compose exec -T db createdb -U deskflow deskflow_restore_test
docker compose exec -T db pg_restore -U deskflow -d deskflow_restore_test < file.dump
docker compose exec -T db dropdb -U deskflow deskflow_restore_test
```

Record the date of the last successful rehearsal; that date is the real backup
confidence, not the backup date.

## Automation

```cron
15 2 * * * cd /srv/deskflow && ./scripts/backup_db.sh >> logs/backup.log 2>&1
```

Add retention (keep 14 daily, 4 weekly) once the volume is known. Do not delete
old backups until a newer one has been verified.

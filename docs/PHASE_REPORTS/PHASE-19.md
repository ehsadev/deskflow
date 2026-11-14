# PHASE 19 — Offline development

**Status:** `COMPLETED` for Windows x86_64 / Python 3.13 (see limitations)
**Date:** 2026-11-15
**Previous state:** `IN_PROGRESS` — scripts and prose existed, but no bundle had
been generated, and the documented install path did not work offline.

## Objective

Make DeskFlow installable and operable without network access on a prepared
machine: Python dependencies from a wheelhouse, PostgreSQL from a saved image,
repeatable setup, and a backup/restore procedure that can be rehearsed without
touching the development database.

## What already existed

- `scripts/export_offline_bundle.sh` (pip download + `docker save` + checksums)
- `scripts/verify_offline_bundle.sh` (checksum verification)
- `scripts/setup_local.sh` (online bootstrap)
- `scripts/backup_db.sh`, `scripts/restore_db.sh`
- `docs/OFFLINE_DEVELOPMENT.md`, `offline/README.md`, runbooks

The structure was sound and was reused. Three defects and one gap were found by
executing it rather than reading it.

## Defects found by verification

1. **The bundle could not be installed offline (High).**
   `pip download` produced `http_ece-1.2.1.tar.gz` (upstream ships only an
   sdist). A fresh venv failed with:

   ```
   ERROR: Could not find a version that satisfies the requirement setuptools>=40.8.0
   ```

   Pip's build isolation needs setuptools, which was not in the wheelhouse, so
   the advertised `pip install --no-index` path was broken.
2. **`pg_restore --list -` is invalid (Medium).** The backup verification and
   both runbooks passed `-` as a filename; `pg_restore` reads stdin only when no
   filename is given. The command always failed, which the old backup script did
   not check for.
3. **Backups were not verified (Medium).** The script only checked that the file
   was non-empty, so an unreadable archive could be reported as success.
4. **Restore could only target the live development database (High risk).** There
   was no way to rehearse a restore without replacing the working database.

## Changes

### `scripts/export_offline_bundle.sh`

- Builds **wheels** with `pip wheel` instead of downloading distributions, so
  the offline machine needs no build backend or compiler. Non-wheel files left
  by older bundles are moved to `offline/requirements/sdists/` (preserved, not
  deleted).
- `--dev` includes `requirements/dev.txt` (Ruff) in the same wheelhouse.
- Validates prerequisites (Python, Docker daemon, `sha256sum`), fails non-zero,
  and refuses to report success on an empty image archive or zero wheels.
- Records `python-version.txt`, `platform.txt`, `pip-version.txt` and
  `bundle-created-at.txt`, so a bundle's compatibility is inspectable.
- Cross-platform Python detection (`PYTHON`, `.venv/Scripts`, `.venv/bin`,
  `python3`).

### `scripts/verify_offline_bundle.sh`

- Fails when wheels are absent, checksums are missing or mismatched, the image
  archive is empty, or the requirements snapshot drifted from
  `requirements/base.txt`.
- Runs `pip install --dry-run --no-index --find-links offline/wheels` against the
  snapshot: the check that actually catches an unsatisfiable wheelhouse.
- Prints the recorded platform and creation date.

### `scripts/setup_local.sh`

- `OFFLINE=1` installs from the wheelhouse and verifies it first.
- `VENV_DIR` overrides the environment location.
- Generates `DJANGO_SECRET_KEY` with Python's `secrets` instead of requiring
  Django before the virtualenv exists.
- Works on POSIX (`bin/python`) as well as Windows (`Scripts/python.exe`), and
  runs `makemigrations --check` at the end.
- Leaves an existing `.env` untouched.

### `scripts/backup_db.sh`

- `--database NAME` dumps an isolated database; names are restricted to
  `[A-Za-z0-9_]`.
- Verifies the new archive with `pg_restore --list` and deletes only its own
  failed output, exiting non-zero.

### `scripts/restore_db.sh`

- `--database NAME` restores into an existing isolated database, enabling safe
  rehearsals. Refuses a missing target with a `createdb` hint.
- Accepts `--yes` anywhere, rejects unknown options and extra dump arguments,
  and keeps the destructive default unchanged.

### Documentation

- `docs/OFFLINE_DEVELOPMENT.md` rewritten: verified bundle build, per-platform
  wheel requirements, transfer, checksum verification, offline install, image
  load, configuration, migrations/tests, backup/restore rehearsal, and
  troubleshooting (including the sdist failure and `pg_restore` stdin rule).
- `offline/README.md` updated to match the scripts and layout.
- `RUNBOOKS/DATABASE_BACKUP.md` and `RUNBOOKS/DATABASE_RESTORE.md` corrected
  (`pg_restore --list` without `-`).

## Verification evidence

Environment: Windows 11 (MINGW64), Python 3.13.7, Docker 29.9.3
(`linux/x86_64`), PostgreSQL 17.11 in `postgres:17-alpine`, host port 5433.

| Command | Result |
|---|---|
| `./scripts/export_offline_bundle.sh` | exit 0; 37 wheels; `postgres-17-alpine.tar` 113 MB; metadata written |
| `./scripts/verify_offline_bundle.sh` | exit 0; all wheel/image checksums OK; snapshot matches; offline resolution OK |
| fresh venv + `pip install --no-index --find-links offline/wheels -r requirements/base.txt` | exit 0; 37 packages installed; no network; no compiler |
| `manage.py check` with that venv | no issues |
| `manage.py test tests.test_security` with that venv | 17 tests, OK |
| `docker load -i offline/docker-images/postgres-17-alpine.tar` | image id unchanged: `sha256:d3244e8ce3f165ee3c93d9c4a4b1d0fe48b3a89e2287b717fdcbbde92d405065` |
| `./scripts/backup_db.sh` | valid custom-format dump; `pg_restore --list` OK; 318 TOC entries, 29 table-data sections |
| `./scripts/backup_db.sh --database deskflow_p19_src` | exit 0; isolated dump written and verified |
| `./scripts/restore_db.sh <dump> --yes --database deskflow_p19_dst` | exit 0; probe row restored (`offline-restore-ok`) |
| `./scripts/restore_db.sh <dump>` (no `--yes`) | exit 2; nothing changed |
| restore with a missing `--database` target | exit 2 with a `createdb` hint; nothing changed |
| invalid database name | rejected before any database command |
| `VENV_DIR=/tmp/… OFFLINE=1 ./scripts/setup_local.sh` | exit 0; fresh venv from wheelhouse; `check`, `migrate`, `makemigrations --check` OK |
| `manage.py test tests` (project venv) | **264 tests, OK**, exit 0, 224 s |
| `bash -n scripts/*.sh` | all five parse |

The development database was never restored into, dropped, or reset. The only
operations against it were read-only `pg_dump`s.

## Supported platforms

| Target | Status |
|---|---|
| Windows x86_64, Python 3.13.7 | Verified end-to-end (this report) |
| Linux x86_64, Python 3.13 | Procedure documented; bundle not generated or tested here |
| macOS | Not verified |
| Python 3.12 / 3.14 / 3.15 | Supported by the application; wheels must be built with that interpreter |
| Docker engine able to run Linux containers | Required for `postgres:17-alpine`; only Docker 29.9.3/linux-amd64 tested |

## Known limitations

- The bundle is platform- and Python-minor-specific by design; there is no
  cross-platform build. One bundle per target is required.
- `http_ece` is built into a wheel on the export machine; that machine therefore
  needs a working build toolchain even though the offline target does not.
- Checksums detect corruption, not provenance; the bundle is unsigned.
- `offline/` artifacts are git-ignored (wheels, image, dumps) and are not
  reproducible from the repository alone without network access.
- `docs/` is ignored by the local `.gitignore`, so this report is untracked
  unless force-added. That ignore entry is a pre-existing user change and was
  not modified.
- The `docker compose` warning about an unset `$…` variable observed locally
  comes from a `$` inside a `.env` value; it is an environment issue, not a
  repository defect, and `.env` was not modified. It is documented in
  troubleshooting.

## Remaining manual verification

1. Generate and verify a bundle on the actual Linux target (or matching VM) and
   run the suite there.
2. Load the image on the target's Docker engine version (only 29.9.3 tested).
3. Restore a production-sized dump (the rehearsal used a 4 KB probe database).
4. Re-run the complete offline checklist on a genuinely disconnected machine.

## Completion assessment

Phase 19's objective — a reproducible offline install and operation path — is
implemented and verified for the environment available here. The previous
blocker (an offline install that could not install) is fixed and covered by an
automated verification command. Marking the phase `COMPLETED` is supported for
`win_amd64`/Python 3.13; other platforms still require the documented bundle
generation and are explicitly not claimed.

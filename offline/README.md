# Offline bundle

This directory holds artifacts that make DeskFlow developable without network
access. **Almost nothing here is committed** — the bundle is generated locally
because it is large, platform-specific, and not source.

## Layout

```
offline/
├── README.md            (committed)
├── requirements/        base.txt copy, platform/python/pip metadata (generated)
│   └── sdists/          source archives moved aside, never installed (generated)
├── wheels/              *.whl for the pinned runtime set (generated, git-ignored)
├── docker-images/       postgres-17-alpine.tar (generated, git-ignored)
├── backups/             *.dump database backups (generated, git-ignored)
├── scripts/             reserved for bundle helpers (committed placeholder)
└── checksums/           sha256 manifests (generated)
```

## Generate (on a connected machine)

```bash
./scripts/export_offline_bundle.sh          # runtime dependencies
./scripts/export_offline_bundle.sh --dev    # runtime + ruff
```

The script builds wheels (not sdists) for the current platform and Python
version, saves `postgres:17-alpine`, and writes checksums plus
`requirements/platform.txt`. A bundle is only valid for the platform it was
built on.

## Verify and install

```bash
./scripts/verify_offline_bundle.sh

python -m venv .venv
.venv/Scripts/python.exe -m pip install --no-index --find-links offline/wheels \
  -r offline/requirements/base.txt

docker load -i offline/docker-images/postgres-17-alpine.tar
docker compose up -d
```

Or in one step: `OFFLINE=1 ./scripts/setup_local.sh`.

## Backups and isolated restores

```bash
./scripts/backup_db.sh
docker compose exec -T db createdb -U deskflow deskflow_restore_test
./scripts/restore_db.sh offline/backups/<file>.dump --yes \
  --database deskflow_restore_test
```

`--database` keeps a rehearsal away from the development database.

## What is safe to commit

| Item | Commit? |
|---|---|
| This README, `scripts/` helpers | Yes |
| `requirements/base.txt` | Yes (it is the version inventory) |
| `wheels/*.whl` | No — large binaries |
| `docker-images/*.tar` | No — hundreds of MB |
| `backups/*.dump` | **Never** — contains user data |
| `checksums/*.sha256` | Optional; regenerate rather than trust stale hashes |

Never place credentials, `.env` files, or provider tokens in this directory.

## Caveats

- Wheels are platform- and Python-minor-version specific. A Windows wheelhouse
  will not satisfy a Linux host; generate a bundle per target.
- A Docker image archive requires a running daemon to load; it does not remove
  the need for Docker itself.
- External notification providers cannot work offline. They are designed to
  report `SKIPPED` and keep the data, not to fabricate success.

See `docs/OFFLINE_DEVELOPMENT.md` for the full procedure and troubleshooting.

# Offline bundle

This directory holds artifacts that make DeskFlow developable without network
access. **Almost nothing here is committed** — the bundle is generated locally
because it is large, platform-specific, and not source.

## Layout

```
offline/
├── README.md            (committed)
├── requirements/        base.txt copy + python version (generated)
├── wheels/              *.whl for the pinned runtime set (generated, git-ignored)
├── docker-images/       postgres-17-alpine.tar (generated, git-ignored)
├── backups/             *.dump database backups (generated, git-ignored)
├── scripts/             reserved for bundle helpers (committed placeholder)
└── checksums/           sha256 manifests (generated)
```

## Generate (on a connected machine)

```bash
./scripts/export_offline_bundle.sh
```

Then copy the whole `offline/` directory to the disconnected machine.

## Verify and install

```bash
./scripts/verify_offline_bundle.sh

python -m venv .venv
.venv/Scripts/python.exe -m pip install --no-index --find-links offline/wheels -r requirements/base.txt

docker load -i offline/docker-images/postgres-17-alpine.tar
docker compose up -d
```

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
  will not satisfy a Linux host.
- A Docker image archive requires a running daemon to load; it does not remove
  the need for Docker itself.
- External notification providers cannot work offline. They are designed to
  report `SKIPPED` and keep the data, not to fabricate success.

See `docs/OFFLINE_DEVELOPMENT.md` for the full procedure.

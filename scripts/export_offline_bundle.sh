#!/usr/bin/env bash
# Prepare an offline bundle: Python wheels, the PostgreSQL image, and checksums.
#
# Run this on a machine WITH network access, on the same OS/architecture and
# Python minor version as the offline target. Wheels are platform-specific.
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-./.venv/Scripts/python.exe}"
[ -x "$PYTHON" ] || PYTHON="python"

mkdir -p offline/wheels offline/docker-images offline/checksums offline/requirements

echo "== 1/3 downloading Python wheels =="
"$PYTHON" -m pip download -r requirements/base.txt -d offline/wheels

echo "== 2/3 saving the PostgreSQL image =="
docker pull postgres:17-alpine
docker save postgres:17-alpine -o offline/docker-images/postgres-17-alpine.tar

echo "== 3/3 writing checksums =="
cp requirements/base.txt offline/requirements/base.txt
( cd offline/wheels && sha256sum ./*.whl > ../checksums/wheels.sha256 )
( cd offline/docker-images && sha256sum ./*.tar > ../checksums/docker-images.sha256 )
"$PYTHON" --version > offline/requirements/python-version.txt

echo "bundle ready:"
ls -lh offline/wheels | tail -n +1
ls -lh offline/docker-images
echo
echo "Copy offline/ to the disconnected machine, then follow docs/OFFLINE_DEVELOPMENT.md"

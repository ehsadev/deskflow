#!/usr/bin/env bash
# Verify an offline bundle's checksums before trusting it.
set -euo pipefail

cd "$(dirname "$0")/.."

status=0

if [ -f offline/checksums/wheels.sha256 ]; then
  echo "== wheels =="
  ( cd offline/wheels && sha256sum -c ../checksums/wheels.sha256 ) || status=1
else
  echo "missing: offline/checksums/wheels.sha256 (run ./scripts/export_offline_bundle.sh)"
  status=1
fi

if [ -f offline/checksums/docker-images.sha256 ]; then
  echo "== docker images =="
  ( cd offline/docker-images && sha256sum -c ../checksums/docker-images.sha256 ) || status=1
else
  echo "missing: offline/checksums/docker-images.sha256"
  status=1
fi

if [ "$status" -ne 0 ]; then
  echo "verification FAILED" >&2
  exit 1
fi
echo "verification OK"

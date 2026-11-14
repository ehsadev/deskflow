#!/usr/bin/env bash
# Verify an offline bundle: checksums, requirements snapshot, and that the
# wheelhouse can actually resolve the pinned requirements with no network.
#
#   ./scripts/verify_offline_bundle.sh                 # full verification
#   ./scripts/verify_offline_bundle.sh --checksums-only
#
# `--checksums-only` skips the pip resolution step so artifacts can be checked
# before a virtual environment exists (the setup script does this).
set -euo pipefail

cd "$(dirname "$0")/.."

CHECKSUMS_ONLY=0
case "${1:-}" in
  --checksums-only) CHECKSUMS_ONLY=1 ;;
  "")
    ;;
  *)
    echo "usage: $0 [--checksums-only]" >&2
    exit 2
    ;;
esac

fail() {
  echo "verification FAILED: $*" >&2
  exit 1
}

command -v sha256sum >/dev/null 2>&1 || fail "sha256sum is required (coreutils)"

[ -d offline/wheels ] || fail "missing offline/wheels (run ./scripts/export_offline_bundle.sh)"
wheel_count=$(find offline/wheels -maxdepth 1 -name '*.whl' | wc -l | tr -d ' ')
[ "$wheel_count" -gt 0 ] || fail "offline/wheels contains no wheels"
echo "wheel count: $wheel_count"

[ -f offline/checksums/wheels.sha256 ] \
  || fail "missing offline/checksums/wheels.sha256"
echo "== wheels =="
( cd offline/wheels && sha256sum -c ../checksums/wheels.sha256 ) || fail "wheel checksum mismatch"

[ -f offline/checksums/docker-images.sha256 ] \
  || fail "missing offline/checksums/docker-images.sha256"
echo "== docker images =="
( cd offline/docker-images && sha256sum -c ../checksums/docker-images.sha256 ) \
  || fail "docker image checksum mismatch"

[ -s offline/docker-images/postgres-17-alpine.tar ] \
  || fail "postgres-17-alpine.tar is missing or empty"
[ -f offline/docker-images/postgres-17-alpine.tar ] \
  || fail "postgres-17-alpine.tar is missing"

[ -f offline/requirements/base.txt ] || fail "missing offline/requirements/base.txt"
cmp -s requirements/base.txt offline/requirements/base.txt \
  || fail "offline/requirements/base.txt differs from requirements/base.txt; regenerate the bundle"

if [ "$CHECKSUMS_ONLY" -eq 0 ]; then
  if [ -n "${PYTHON:-}" ]; then
    [ -x "$PYTHON" ] || fail "PYTHON=$PYTHON is not executable"
  elif [ -x ./.venv/Scripts/python.exe ]; then
    PYTHON=./.venv/Scripts/python.exe
  elif [ -x ./.venv/bin/python ]; then
    PYTHON=./.venv/bin/python
  elif command -v python3 >/dev/null 2>&1; then
    PYTHON=python3
  else
    PYTHON=python
  fi
  "$PYTHON" --version >/dev/null 2>&1 || fail "no usable Python (set PYTHON=...)"

  echo "== offline resolution =="
  "$PYTHON" -m pip install --dry-run --no-index \
    --find-links offline/wheels -r offline/requirements/base.txt >/dev/null \
    || fail "the wheelhouse cannot satisfy requirements/base.txt offline"
fi

if find offline/wheels -maxdepth 1 -type f ! -name '*.whl' ! -name '.*' | grep -q .; then
  echo "warning: non-wheel files remain in offline/wheels; pip ignores them" >&2
fi

echo
if [ "$CHECKSUMS_ONLY" -eq 1 ]; then
  echo "checksum verification OK"
else
  echo "verification OK"
fi
cat offline/requirements/platform.txt 2>/dev/null || true
echo "bundle created at: $(cat offline/requirements/bundle-created-at.txt 2>/dev/null || echo unknown)"

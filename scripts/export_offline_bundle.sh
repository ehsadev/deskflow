#!/usr/bin/env bash
# Build an offline bundle for *this* OS/architecture and Python version:
# a wheelhouse, the postgres:17-alpine image archive, and checksums.
#
#   ./scripts/export_offline_bundle.sh          # runtime dependencies only
#   ./scripts/export_offline_bundle.sh --dev    # runtime + ruff
#
# Run on a connected machine whose OS/architecture and Python minor version
# match the disconnected target. Wheels are not portable across those.
set -euo pipefail

cd "$(dirname "$0")/.."

die() {
  echo "error: $*" >&2
  exit 1
}

INCLUDE_DEV=0
case "${1:-}" in
  "") ;;
  --dev) INCLUDE_DEV=1 ;;
  -h | --help)
    sed -n '2,10p' "$0"
    exit 0
    ;;
  *) die "unknown argument: ${1}; use --dev or --help" ;;
esac

if [ -n "${PYTHON:-}" ]; then
  [ -x "$PYTHON" ] || die "PYTHON=$PYTHON is not executable"
elif [ -x ./.venv/Scripts/python.exe ]; then
  PYTHON=./.venv/Scripts/python.exe
elif [ -x ./.venv/bin/python ]; then
  PYTHON=./.venv/bin/python
elif command -v python3 >/dev/null 2>&1; then
  PYTHON=python3
else
  PYTHON=python
fi
"$PYTHON" --version >/dev/null 2>&1 || die "no usable Python (set PYTHON=...)"

command -v docker >/dev/null 2>&1 || die "docker is not installed"
docker info >/dev/null 2>&1 || die "the Docker daemon is not running"
command -v sha256sum >/dev/null 2>&1 || die "sha256sum is required (coreutils)"

REQUIREMENTS=requirements/base.txt
[ "$INCLUDE_DEV" -eq 1 ] && REQUIREMENTS=requirements/dev.txt

mkdir -p offline/wheels offline/docker-images offline/checksums \
  offline/requirements/sdists

# A source distribution would need a build backend on the offline machine, and
# pip's build isolation would try to download setuptools. Build wheels here (the
# connected machine has the toolchain) so the target installs without one.
# Existing non-wheel files are preserved under offline/requirements/sdists/.
if find offline/wheels -maxdepth 1 -type f ! -name '*.whl' ! -name '.*' | grep -q .; then
  echo "moving non-wheel files out of the wheelhouse ..."
  find offline/wheels -maxdepth 1 -type f ! -name '*.whl' ! -name '.*' \
    -exec mv {} offline/requirements/sdists/ \;
fi

echo "== 1/4 building wheels from $REQUIREMENTS =="
"$PYTHON" -m pip wheel --wheel-dir offline/wheels -r "$REQUIREMENTS"

wheel_count=$(find offline/wheels -maxdepth 1 -name '*.whl' | wc -l | tr -d ' ')
[ "$wheel_count" -gt 0 ] || die "no wheels were produced"

echo "== 2/4 saving postgres:17-alpine =="
docker pull postgres:17-alpine
docker save postgres:17-alpine -o offline/docker-images/postgres-17-alpine.tar
[ -s offline/docker-images/postgres-17-alpine.tar ] \
  || die "docker save produced an empty archive"

echo "== 3/4 recording requirements and platform =="
cp requirements/base.txt offline/requirements/base.txt
[ "$INCLUDE_DEV" -eq 1 ] && cp requirements/dev.txt offline/requirements/dev.txt
"$PYTHON" --version > offline/requirements/python-version.txt
"$PYTHON" - <<'PY' > offline/requirements/platform.txt
import platform
import sys

print(f"python: {platform.python_version()}")
print(f"platform: {platform.platform()}")
print(f"system: {sys.platform}")
print(f"machine: {platform.machine()}")
PY
"$PYTHON" -m pip --version > offline/requirements/pip-version.txt
date -u +"%Y-%m-%dT%H:%M:%SZ" > offline/requirements/bundle-created-at.txt

echo "== 4/4 writing checksums =="
( cd offline/wheels && sha256sum ./*.whl > ../checksums/wheels.sha256 )
( cd offline/docker-images && sha256sum ./*.tar > ../checksums/docker-images.sha256 )

echo
echo "bundle ready: ${wheel_count} wheels, $(du -h offline/docker-images/postgres-17-alpine.tar | cut -f1) image"
cat offline/requirements/platform.txt
echo
echo "copy offline/ to the disconnected machine, then run:"
echo "  ./scripts/verify_offline_bundle.sh"

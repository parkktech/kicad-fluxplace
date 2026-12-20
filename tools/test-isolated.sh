#!/usr/bin/env bash
# Run the test suite so that no process of it can write outside a fresh temp directory or reach the network.
#   tools/test-isolated.sh [pytest arguments]          default: -q -n 8 tests
# Needs bubblewrap (bwrap); no root.  The whole file system is read-only, this checkout included; /tmp is the fresh directory, gone afterwards.
# FXTEST_INPUTS=DIR[:DIR]  directories under /tmp that stay visible, read-only (inputs of tests/project).
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
command -v bwrap >/dev/null || { echo "test-isolated: bubblewrap (bwrap) is not installed; refusing to run unprotected" >&2; exit 97; }
tmp=$(mktemp -d "${FXTEST_BASE:-/tmp}/fxtest.XXXXXX")
trap 'chmod -R u+w "$tmp" 2>/dev/null; rm -rf "$tmp"' EXIT
[ $# -gt 0 ] || set -- -q -n 8 tests
binds=()
IFS=: read -ra inputs <<< "${FXTEST_INPUTS:-}"
for d in "${inputs[@]}"; do [ -n "$d" ] && binds+=(--ro-bind "$d" "$d"); done
mkdir -p "$tmp"/{cache,config,data,kicad}
rc=0
bwrap --ro-bind / / --dev /dev --proc /proc --bind "$tmp" /tmp "${binds[@]}" --unshare-net --die-with-parent --chdir "$repo" \
  --setenv TMPDIR /tmp --setenv XDG_CACHE_HOME /tmp/cache --setenv XDG_CONFIG_HOME /tmp/config --setenv XDG_DATA_HOME /tmp/data \
  --setenv KICAD_CONFIG_HOME /tmp/kicad --setenv PYTHONDONTWRITEBYTECODE 1 \
  bash -c 'for d in "$HOME" "$PWD"; do if touch "$d/.fxtest-probe" 2>/dev/null; then rm -f "$d/.fxtest-probe"; echo "test-isolated: $d is writable, refusing to run" >&2; exit 97; fi; done
           exec "$@"' _ "${PYTHON:-/usr/bin/python3}" -m pytest -p no:cacheprovider "$@" || rc=$?
exit $rc

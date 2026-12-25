#!/bin/sh
# Invoked ONLY in the independently admitted owned browser container.
set -eu
umask 077
slot=${1:-}; proof=${2:-}; budget=${3:-}
case "$slot" in direct-writer|direct-viewer|proxy-writer|proxy-viewer) ;; *) exit 64 ;; esac
case "$proof" in *[!0-9a-f]*|'') exit 64 ;; esac
[ "${#proof}" = 64 ] || exit 64
case "$budget" in *[!0-9]*|'') exit 64 ;; esac
[ "$budget" -ge 30 ] && [ "$budget" -le 240 ] || exit 64
[ "$(id -u)" -ne 0 ] && [ ! -e /var/run/docker.sock ] || exit 65
export HOME="/tmp/a32-home-$slot" XDG_CACHE_HOME="/tmp/a32-home-$slot/.cache"
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy || :
deps="/tmp/a32-pydeps-$slot"
results="/tmp/a32-results-$slot"
mkdir -m 700 "$HOME" "$deps" "$results"
# Only these freshly created private directories, within the owned tmpfs.
trap 'rm -rf -- "$HOME" "$deps"' EXIT
cd /wheelhouse
sha256sum -c /inputs/WHEEL-SHA256SUMS </dev/null >"$HOME/wheels.log" 2>&1 || { printf '%s\n' '{"rc":1,"phase":"wheel_hash"}'; exit 66; }
python3 -m pip --isolated --disable-pip-version-check --no-input install --no-index --no-deps --only-binary=:all: --require-hashes --no-cache-dir --find-links=/wheelhouse --target "$deps" -r /inputs/requirements.lock </dev/null >"$HOME/pip.log" 2>&1 || { printf '%s\n' '{"rc":1,"phase":"offline_install"}'; exit 67; }
export PYTHONPATH="$deps"
python3 -B /inputs/a32_browser_probe.py --proof /inputs/a32-runtime-proof.json --proof-sha "$proof" --result "$results/session.json" --budget "$budget"

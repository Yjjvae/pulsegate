#!/bin/sh
# Candidate only: executed inside an already inspected owned browser container.
set -eu
umask 077
mode=${1:-}; proof=${2:-}; budget=${3:-}
case "$mode" in direct|proxy) ;; *) exit 64 ;; esac
case "$proof" in *[!0-9a-f]*|'') exit 64 ;; esac
[ "${#proof}" = 64 ] || exit 64
case "$budget" in *[!0-9]*|'') exit 64 ;; esac
[ "$budget" -ge 30 ] && [ "$budget" -le 300 ] || exit 64
[ "$(id -u)" -ne 0 ] || exit 65
[ ! -e /var/run/docker.sock ] || exit 65
export HOME=/tmp/a31-home XDG_CACHE_HOME=/tmp/a31-home/.cache
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
export PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy || :
mkdir -m 700 "$HOME" /tmp/a31-pydeps
cd /wheelhouse
sha256sum -c /inputs/WHEEL-SHA256SUMS </dev/null >/tmp/a31-wheel-check.log 2>&1 || {
  printf '%s\n' '{"rc":1,"phase":"wheel_sha"}'; exit 66;
}
# No pip or browser network access; no dependency resolver fallback or build-from-source.
python3 -m pip --isolated --disable-pip-version-check --no-input install \
    --no-index --no-deps --only-binary=:all: --require-hashes --no-cache-dir \
    --find-links=/wheelhouse --target /tmp/a31-pydeps -r /inputs/requirements.lock \
    </dev/null >/tmp/a31-pip.log 2>&1 || {
  printf '%s\n' '{"rc":1,"phase":"offline_dependency_install"}'; exit 67;
}
export PYTHONPATH=/tmp/a31-pydeps
# A copied new proof and a fresh private /results mount are mandatory; credentials only stdin.
exec python3 -B /inputs/browser_read_probe.py --authorized-isolated-run \
   --runtime-proof /inputs/runtime-proof.json --proof-sha256 "$proof" \
   --result "/results/browser-$mode.json" --budget-seconds "$budget"

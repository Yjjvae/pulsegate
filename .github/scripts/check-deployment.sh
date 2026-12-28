#!/usr/bin/env bash
# CI-only checks: no deployment activation, ECS access or business credentials.
set -euo pipefail
cd "$(dirname "$0")/../.."

for script in check health activate; do
  bash -n "deploy/compose/$script"
done
/usr/bin/python3 -B deploy/compose/test_release.py -v
/usr/bin/python3 -B deploy/monitoring/test_validate_dashboard.py -v
/usr/bin/python3 -B deploy/kubernetes/test_manifests.py -v

# These commands validate configuration only; they do not start a Compose project.
docker compose config --quiet
docker compose -f compose.redis.yaml config --quiet
docker compose -f deploy/monitoring/compose.yaml config --quiet

# Check with the same Prometheus image selected by the monitoring Compose model.
image=$(docker compose -f deploy/monitoring/compose.yaml config --format json |
  /usr/bin/python3 -c 'import json, sys; print(json.load(sys.stdin)["services"]["prometheus"]["image"])')
tmp=$(mktemp -d)
trap 'rm -f -- "$tmp/dashboard-rules.json"; rmdir -- "$tmp"' EXIT
/usr/bin/python3 -B deploy/monitoring/validate_dashboard.py --rules "$tmp/dashboard-rules.json"
# The configured image may run promtool as a non-root user.
chmod a+r "$tmp/dashboard-rules.json"
docker run --rm --network none --entrypoint /bin/promtool \
  --mount "type=bind,source=$PWD/deploy/monitoring/prometheus.yml,target=/etc/prometheus/prometheus.yml,readonly" \
  "$image" check config /etc/prometheus/prometheus.yml
docker run --rm --network none --entrypoint /bin/promtool \
  --mount "type=bind,source=$tmp/dashboard-rules.json,target=/tmp/dashboard-rules.json,readonly" \
  "$image" check rules /tmp/dashboard-rules.json

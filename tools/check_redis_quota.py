#!/usr/bin/env python3
"""Run only against a fresh, disposable compose.redis.yaml project."""
from collections import Counter
import http.client
import os
import subprocess
import time


def compose(*args):
    return subprocess.check_output(["docker", "compose", *args], text=True, timeout=30).strip()


def request(node, path):
    client = http.client.HTTPConnection(node, timeout=3)
    try:
        client.request("GET", path)
        response = client.getresponse()
        body = response.read()
        if response.status == 429:
            assert int(response.getheader("Retry-After")) > 0
        if response.status == 200 and path in ("/strict/", "/local/", "/plain/"):
            assert body == b"hello from mock upstream\n", body
        return response.status, body
    finally:
        client.close()


def load(nodes, path):
    start = time.monotonic()
    counts = Counter()
    for i in range(40):
        time.sleep(max(0, start + i / 20 - time.monotonic()))
        counts[request(nodes[i % 2], path)[0]] += 1
    elapsed = time.monotonic() - start
    print(path, f"{elapsed:.4f}s", dict(counts))
    if path == "/strict/":
        assert 7 <= counts[200] <= 4 + 2 * elapsed
        assert counts[429] == 40 - counts[200]
    else:
        assert counts[200] == 40


def probe(nodes, phase, expected):
    for node in nodes:
        start = time.monotonic()
        statuses = [request(node, path)[0]
                    for path in ("/strict/", "/local/", "/plain/", "/livez")]
        print(phase, node, statuses, f"{time.monotonic()-start:.4f}s")
        assert statuses == [expected, 200, 200, 200]


def main():
    os.environ.setdefault("COMPOSE_FILE", "compose.redis.yaml")
    nodes = [compose("port", service, "8080") for service in ("gateway-a", "gateway-b")]
    load(nodes, "/plain/")
    load(nodes, "/strict/")
    stats = compose("exec", "-T", "redis", "redis-cli", "INFO", "commandstats")
    print(next(line for line in stats.splitlines() if line.startswith("cmdstat_eval:")))
    compose("pause", "redis")
    try:
        probe(nodes, "paused", 503)
    finally:
        compose("unpause", "redis")
    compose("stop", "redis")
    try:
        probe(nodes, "offline", 503)
    finally:
        compose("up", "-d", "--wait", "--no-deps", "redis")
    probe(nodes, "restored", 200)
    for node in nodes:
        metrics = request(node, "/metrics")[1].decode()
        for line in metrics.splitlines():
            if line.startswith("pulsegate_shared_limit_") and "_bucket{" not in line:
                print(node, line)
        assert "pulsegate_shared_limit_pending 0\n" in metrics
        assert 'outcome="fallback"} 2\n' in metrics
        assert 'outcome="timeout"}' in metrics


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Local diagnostics. Preserve observations as JSON, including current P0 failures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection, IncompleteRead
import json
import os
from pathlib import Path
import socket
from subprocess import Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parents[1]
GATEWAY = os.environ.get("PULSEGATE_BIN", ROOT / "build/p0-release/app/pulsegate")
HOST = "127.0.0.1"


def free_port():
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def wait_until(proc, condition):
    deadline = monotonic() + 3
    while monotonic() < deadline and proc.poll() is None:
        if condition():
            return
        sleep(0.005)
    raise RuntimeError(f"Startup or request synchronization failed for {proc.args}")


@contextmanager
def process(command, log, port):
    def ready():
        try:
            with socket.create_connection((HOST, port), 0.1):
                return True
        except OSError:
            return False

    with log.open("w") as out:
        proc = Popen(command, stdout=out, stderr=out)
        try:
            wait_until(proc, ready)
            yield proc
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
            if proc.returncode not in (0, -15):
                raise RuntimeError(log.read_text()[-2048:])


def get(port, path):
    conn = HTTPConnection(HOST, port, timeout=4)
    start = monotonic()
    try:
        conn.request("GET", path, headers={"Connection": "close"})
        response = conn.getresponse()
        try:
            body = response.read().decode().strip()
        except IncompleteRead:
            body = "<incomplete>"
        return dict(status=response.status, body=body, ms=round((monotonic() - start) * 1000, 2))
    finally:
        conn.close()


def run(name, *options, queued=False):
    with TemporaryDirectory() as temp:
        path = Path(temp)
        mock_log, log = path / "mock", path / "gateway"
        mock = free_port()
        cmd = [sys.executable, ROOT / "tools/mock_upstream.py", "--port", str(mock), *options]
        with process(cmd, mock_log, mock) as upstream:
            port = free_port()
            config = path / "gateway.yaml"
            config.write_text(f"""server:
  listen_host: {HOST}
  listen_port: {port}
  io_threads: 2
routes:
  - path_prefix: /proxy/
    upstream: demo
upstreams:
  - name: demo
    endpoints: ["{HOST}:{mock}"]
    max_connections_per_endpoint: 1
logging:
  level: info
  format: json
""")
            with process([GATEWAY, "--config", config], log, port):
                if queued:
                    with ThreadPoolExecutor(1) as pool:
                        first = pool.submit(get, port, "/proxy/A")
                        wait_until(upstream, lambda: "request_id=1\n" in mock_log.read_text())
                        second = get(port, "/proxy/B")
                        replies = [first.result(), second]
                else:
                    replies = []
                    for i in range(4 if name in ("close", "reuse", "breaker") else 1):
                        replies.append(get(port, f"/proxy/{i}"))
                        sleep(0.025)
                metrics = get(port, "/metrics")["body"]
        return dict(
            case=name, replies=replies,
            upstream=[line for line in mock_log.read_text().splitlines()
                      if "request_id=" in line and "request_id=-" not in line],
            access=[json.loads(line) for line in log.read_text().splitlines()
                    if line.startswith("{") and "/proxy/" in line],
            metrics=[line for line in metrics.splitlines()
                     if line.startswith(("pulsegate_http_requests_total{",
                                         "pulsegate_upstream_requests_total{",
                                         "pulsegate_circuit_state{"))],
        )


if __name__ == "__main__":
    for result in (
        run("close"), run("reuse", "--keep-alive"),
        run("upstream-503", "--status", "503", "--keep-alive"),
        run("breaker", "--status", "503", "--keep-alive"),
        run("truncated", "--close-after-header", "--delay-ms", "140", queued=True),
        run("queued-control", "--keep-alive", "--delay-ms", "140", queued=True),
    ):
        print(json.dumps(result))

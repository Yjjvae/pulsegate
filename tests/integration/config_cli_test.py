"""Exercise the installed-style entry point using only loopback and the standard library."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import http.client
import http.server
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

BIN = sys.argv.pop(1)
ROOT = Path(__file__).resolve().parents[2]


class EchoPath(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = self.path.encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ConfigCliTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "test.yaml"

    def invoke(self, *args):
        return subprocess.run([BIN, *args], timeout=3, capture_output=True, text=True)

    def test_check_neither_binds_nor_contacts_upstream(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            self.config.write_text(f"""server: {{listen_port: {port}}}
upstreams:
  - name: demo
    endpoints: ["127.0.0.1:{port}", "upstream-b:9000"]
routes:
  - {{path_prefix: /proxy/, upstream: demo}}
""")
            result = self.invoke("--check-config", self.config)
            self.assertEqual(result.returncode, 0, result.stderr)
            listener.setblocking(False)
            with self.assertRaises(BlockingIOError):
                listener.accept()

    def test_shared_limit_requires_provider_before_startup(self):
        settings = """upstreams:
  - {name: demo, endpoints: ["127.0.0.1:9001"]}
routes:
  - path_prefix: /catalog/
    upstream: demo
    shared_rate_limit: {enabled: false, requests_per_second: 10, burst: 2}
"""
        self.config.write_text(settings)
        self.assertEqual(self.invoke("--check-config", self.config).returncode, 0)
        self.config.write_text(settings.replace("enabled: false", "enabled: true"))
        for mode in ("--check-config", "--config"):
            result = self.invoke(mode, self.config)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("routes[0].shared_rate_limit.enabled", result.stderr)
            self.assertRegex(result.stderr, r"unavailable in this build|requires redis.host")

    def test_invalid_redis_config_is_reported_before_dial(self):
        self.config.write_text("""redis: {host: "", port: 65536, max_pending: 0, key_prefix: "", typo: 1}
""")
        result = self.invoke("--check-config", self.config)
        self.assertNotEqual(result.returncode, 0)
        for field in ("host", "port", "max_pending", "key_prefix", "typo"):
            self.assertIn("redis." + field, result.stderr)

    def test_examples_and_usage(self):
        for name in ("example", "docker"):
            result = self.invoke("--check-config", ROOT / f"config/pulsegate.{name}.yaml")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--check-config", self.invoke("--help").stdout)
        self.assertNotEqual(self.invoke("--check-config").returncode, 0)
        self.assertNotEqual(self.invoke("--config").returncode, 0)
        self.assertNotEqual(self.invoke("--config", self.config, "--threads", "3").returncode, 0)
        self.assertNotEqual(self.invoke("--version", "--help").returncode, 0)
        self.assertEqual(self.invoke("--version").returncode, 0)

    def test_reload_rejects_static_and_removed_settings_then_accepts_logging(self):
        proc = self.serve("logging: {level: critical}\n", stderr=subprocess.PIPE)
        server = self.config.read_text().splitlines()[0]
        for change, expected in [
            ("global_rate_limit: {requests_per_second: 1, burst: 1}", b"requires restart: global_rate_limit"),
            ("upstreams: [{name: test, endpoints: ['localhost:80'], pool_shards: 1}]",
             b"upstreams[0].pool_shards"),
            ("logging: {level: warn}", b"configuration snapshot reloaded"),
        ]:
            self.config.write_text(f"{server}\n{change}\n")
            proc.send_signal(signal.SIGHUP)
            self.assertTrue(select.select([proc.stderr], [], [], 3)[0], change)
            self.assertIn(expected, proc.stderr.readline())
        self.assertEqual(self.get("/healthz")[0], 200)

    def test_reload_applies_pool_capacity_to_active_and_lazy_pools(self):
        entered = {name: threading.Event() for name in ("a", "b", "c", "d")}
        release = {name: threading.Event() for name in entered}

        class HeldResponse(EchoPath):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                if self.path == "/healthz":
                    self.send_response(200)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                name = self.path.rsplit("/", 1)[-1]
                if name in entered:
                    entered[name].set()
                    if not release[name].wait(8):
                        self.send_error(500)
                        return
                super().do_GET()

        port = self.start_upstream(HeldResponse)

        def settings(maximum, idle, lazy_max=1):
            return f"""upstreams:
  - name: demo
    endpoints: ["127.0.0.1:{port}"]
    response_timeout_ms: 10000
    max_connections_per_endpoint: {maximum}
    max_idle_connections_per_endpoint: {idle}
  - name: active
    endpoints: ["127.0.0.1:{port}"]
    response_timeout_ms: 10000
    max_connections_per_endpoint: {lazy_max}
    max_idle_connections_per_endpoint: {lazy_max}
  - name: lazy
    endpoints: ["127.0.0.1:{port}"]
    response_timeout_ms: 10000
    max_connections_per_endpoint: {lazy_max}
    max_idle_connections_per_endpoint: {lazy_max}
routes:
  - {{path_prefix: /proxy/, upstream: demo}}
  - {{path_prefix: /active/, upstream: active}}
  - {{path_prefix: /lazy/, upstream: lazy}}
logging: {{level: critical}}
"""

        proc = self.serve(settings(1, 1), stderr=subprocess.PIPE)
        server = self.config.read_text().splitlines()[0]

        def reload(maximum, idle, lazy_max=1, expected=b"configuration snapshot reloaded"):
            self.config.write_text(server + "\n" + settings(maximum, idle, lazy_max))
            proc.send_signal(signal.SIGHUP)
            self.assertTrue(select.select([proc.stderr], [], [], 3)[0])
            self.assertIn(expected, proc.stderr.readline())

        def wait_for_waiter():
            deadline = time.monotonic() + 0.8
            while time.monotonic() < deadline:
                if b"pulsegate_upstream_pool_waiters 1\n" in self.get("/metrics")[1]:
                    return
                time.sleep(0.005)
            self.fail("second lease never entered the pool wait queue")

        def held_request(path):
            with closing(http.client.HTTPConnection("127.0.0.1", self.port,
                                                    timeout=8)) as client:
                client.request("GET", path, headers={"Connection": "close"})
                response = client.getresponse()
                return response.status, response.read()

        with ThreadPoolExecutor(max_workers=4) as executor:
            try:
                # Initialise two pools before reload and hold their only leases.
                d = executor.submit(held_request, "/active/d")
                self.assertTrue(entered["d"].wait(2))
                a = executor.submit(held_request, "/proxy/a")
                self.assertTrue(entered["a"].wait(2))
                b = executor.submit(held_request, "/proxy/b")
                wait_for_waiter()
                reload(2, 2, 2)
                # The old lease is still active; increasing capacity wakes B.
                self.assertTrue(entered["b"].wait(2))
                self.assertFalse(a.done())
                self.assertFalse(d.done())
                self.assertEqual(self.get("/active/free"), (200, b"/active/free"))
                release["d"].set()
                self.assertEqual(d.result(timeout=2), (200, b"/active/d"))
                reload(1, 1, 2)
                # Both old leases remain valid. After A is returned, B still
                # consumes the only new slot, so another request is rejected.
                release["a"].set()
                self.assertEqual(a.result(timeout=2), (200, b"/proxy/a"))
                self.assertEqual(self.get("/proxy/free")[0], 503)
                release["b"].set()
                self.assertEqual(b.result(timeout=2), (200, b"/proxy/b"))
                self.assertEqual(self.get("/proxy/free"), (200, b"/proxy/free"))
                # A rejected candidate leaves the running limits unchanged.
                reload(1, 2, 2, b"max_idle_connections_per_endpoint")
                # The lazy endpoint has never acquired a lease before reload.
                c = executor.submit(held_request, "/lazy/c")
                self.assertTrue(entered["c"].wait(2))
                self.assertEqual(self.get("/lazy/free"), (200, b"/lazy/free"))
                release["c"].set()
                self.assertEqual(c.result(timeout=2), (200, b"/lazy/c"))
            finally:
                for event in release.values():
                    event.set()

    def test_migration_errors(self):
        self.config.write_text("server: {output_low_water_bytes: 42}\n")
        for mode in ("--check-config", "--config"):
            result = self.invoke(mode, self.config)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("server.output_low_water_bytes", result.stderr)
        for flag, field in [
            ("--listen", "server.listen_host"),
            ("--threads", "server.io_threads"),
            ("--proxy-upstream", "endpoints"),
            ("--rate-limit", "global_rate_limit"),
            ("--proxy-rate-per-client", "per_client"),
            ("--proxy-cache-shards", "response cache removed"),
            ("--proxy-cache-ttl-ms=1000", "response cache removed"),
            ("--proxy-cache-max-bytes", "response cache removed"),
            ("--proxy-cache-entry-max-bytes", "response cache removed"),
            ("--document-root", "static files"),
        ]:
            with self.subTest(flag=flag):
                result = self.invoke(flag)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(flag.split("=")[0], result.stderr)
                self.assertIn(field, result.stderr)

    def test_chunked_local_roundtrip_and_keepalive(self):
        self.serve("logging: {level: critical}\n")
        with closing(http.client.HTTPConnection("127.0.0.1",self.port, timeout=3)) as client:
            client.request("POST", "/echo", body=iter([b"a\x00", b"b", b"xyz"]), encode_chunked=True)
            with client.getresponse() as reply:
                self.assertEqual((reply.status, reply.read()), (200, b"a\x00bxyz"))
            same = client.sock
            client.request("GET", "/healthz")
            with client.getresponse() as reply:
                self.assertEqual((reply.status, reply.read()), (200, b"ok\n"))
            self.assertIs(same, client.sock)

    def test_global_limit_runs_before_matching(self):
        self.serve("global_rate_limit: {requests_per_second: 0.01, burst: 1, per_client: true}\n")
        self.assertEqual(self.get("/missing")[0], 404)
        self.assertEqual(self.get("/healthz")[0], 429)
        self.assertEqual(self.get("/healthz", "127.0.0.2")[0], 200)

    def start_upstream(self, handler=EchoPath):
        upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(upstream.server_close)
        upstream.calls = 0
        thread = threading.Thread(target=upstream.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(upstream.shutdown)
        return upstream.server_port

    def test_removed_cache_and_migrated_route(self):
        class CountingHandler(EchoPath):
            def do_GET(self):
                if self.path == "/api/item":
                    self.server.calls += 1
                    self.path = str(self.server.calls)
                super().do_GET()

        port = self.start_upstream(CountingHandler)
        settings = f"""upstreams:
  - name: demo
    endpoints: ["127.0.0.1:{port}"]
routes:
  - path_prefix: /api/
    upstream: demo
"""
        self.config.write_text(settings + "    cache: {enabled: true}\n")
        for mode in ("--check-config", "--config"):
            result = self.invoke(mode, self.config)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("routes[0].cache", result.stderr)
            self.assertIn("remove", result.stderr)
        self.serve(settings)
        self.assertEqual(self.get("/api/item"), (200, b"1"))
        self.assertEqual(self.get("/api/item"), (200, b"2"))
        status, metrics = self.get("/metrics")
        self.assertEqual(status, 200)
        self.assertIn(b"pulsegate_http_requests_total", metrics)
        self.assertNotIn(b"pulsegate_cache_", metrics)
        self.assertNotIn(b"pulsegate_response_cache_", metrics)

    def test_route_limit_and_path(self):
        port = self.start_upstream()
        self.serve(f"""upstreams:
  - name: demo
    endpoints: ["127.0.0.1:{port}"]
routes:
  - path_prefix: /proxy/
    upstream: demo
    rate_limit: {{requests_per_second: 0.01, burst: 1, per_client: true}}
""")
        self.assertEqual(self.get("/proxy/item?q=1"), (200, b"/proxy/item?q=1"))
        self.assertEqual(self.get("/proxy/item")[0], 429)
        self.assertEqual(self.get("/proxy/item", "127.0.0.2")[0], 200)
        self.assertEqual(self.get("/healthz")[0], 200)

    def test_sigterm_cancels_stream_after_grace_period(self):
        closed = threading.Event()

        class HangingBody(EchoPath):
            def do_GET(self):
                if self.path != "/proxy/hold":
                    return super().do_GET()
                self.send_response(200)
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"x")
                self.connection.settimeout(3)
                if not self.connection.recv(1):
                    closed.set()

        port = self.start_upstream(HangingBody)
        proc = self.serve(f"""upstreams:
  - name: demo
    endpoints: ["127.0.0.1:{port}"]
    max_connections_per_endpoint: 1
routes:
  - {{path_prefix: /proxy/, upstream: demo}}
""", grace_ms=100)
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)) as client:
            client.request("GET", "/proxy/hold")
            response = client.getresponse()
            self.assertEqual(response.getheader("Content-Length"), "100")
            self.assertIsNone(response.getheader("Transfer-Encoding"))
            self.assertEqual(response.read(1), b"x")
            proc.send_signal(signal.SIGTERM)
            self.assertTrue(closed.wait(2))
            with self.assertRaises(http.client.IncompleteRead):
                response.read()
            self.assertEqual(proc.wait(timeout=3), 0)

    def serve(self, extra, stderr=None, grace_ms=15000):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.config.write_text(
            f"server: {{listen_port: {self.port}, io_threads: 2, "
            f"graceful_shutdown_ms: {grace_ms}}}\n" + extra
        )
        proc = subprocess.Popen([BIN, "--config", self.config], stderr=stderr)
        if proc.stderr:
            self.addCleanup(proc.stderr.close)
        self.addCleanup(self.stop, proc)
        deadline = time.monotonic() + 3
        while proc.poll() is None and time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                    return proc
            except ConnectionRefusedError:
                time.sleep(0.01)
        self.fail("gateway did not start")

    def stop(self, proc):
        proc.terminate()
        try:
            self.assertEqual(proc.wait(timeout=3), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def get(self, path, source="127.0.0.1"):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3,
                                            source_address=(source, 0))
        try:
            client.request("GET", path, headers={"Connection": "close"})
            response = client.getresponse()
            return response.status, response.read()
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()

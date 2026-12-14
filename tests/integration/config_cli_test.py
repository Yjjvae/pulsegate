"""Exercise the installed-style entry point using only loopback and the standard library."""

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
            ("--proxy-cache-shards", "cache.shards"),
            ("--document-root", "static files"),
        ]:
            with self.subTest(flag=flag):
                result = self.invoke(flag)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(flag, result.stderr)
                self.assertIn(field, result.stderr)

    def test_global_limit_runs_before_matching(self):
        self.serve("global_rate_limit: {requests_per_second: 0.01, burst: 1, per_client: true}\n")
        self.assertEqual(self.get("/missing")[0], 404)
        self.assertEqual(self.get("/healthz")[0], 429)
        self.assertEqual(self.get("/healthz", "127.0.0.2")[0], 200)

    def test_route_limit_and_path(self):
        upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), EchoPath)
        self.addCleanup(upstream.server_close)
        thread = threading.Thread(target=upstream.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(upstream.shutdown)
        self.serve(f"""upstreams:
  - name: demo
    endpoints: ["127.0.0.1:{upstream.server_port}"]
routes:
  - path_prefix: /proxy/
    upstream: demo
    rate_limit: {{requests_per_second: 0.01, burst: 1, per_client: true}}
""")
        self.assertEqual(self.get("/proxy/item?q=1"), (200, b"/proxy/item?q=1"))
        self.assertEqual(self.get("/proxy/item")[0], 429)
        self.assertEqual(self.get("/proxy/item", "127.0.0.2")[0], 200)
        self.assertEqual(self.get("/healthz")[0], 200)

    def serve(self, extra, stderr=None):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.config.write_text(f"server: {{listen_port: {self.port}, io_threads: 2}}\n" + extra)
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

"""Two real gateways, one disposable Redis and a loopback HTTP backend."""
import concurrent.futures
import contextlib
import http.client
import http.server
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

BIN, REDIS = sys.argv[1:]
del sys.argv[1:]


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(addr, path):
    client = http.client.HTTPConnection("127.0.0.1", addr, timeout=3)
    try:
        client.request("GET", path)
        response = client.getresponse()
        return response.status, response.getheader("Retry-After"), response.read()
    finally:
        client.close()


def launch(stack, *args):
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL)

    def stop():
        proc.terminate()
        try:
            if proc.wait(timeout=3) != 0:
                raise AssertionError(f"{proc.args[0]} exited with {proc.returncode}")
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise

    stack.callback(stop)
    return proc


def ready(proc, addr):
    for _ in range(200):
        if proc.poll() is not None:
            raise AssertionError(f"{proc.args[0]} exited before listening")
        try:
            with socket.create_connection(("127.0.0.1", addr), timeout=1):
                return
        except OSError:
            time.sleep(.01)
    raise AssertionError("listener did not start")


class Backend(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            self.send_response(204)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


class RedisQuotaTest(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = self.stack.enter_context(tempfile.TemporaryDirectory())
        server = self.stack.enter_context(http.server.ThreadingHTTPServer(("127.0.0.1", 0), Backend))
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.stack.callback(server.shutdown)
        self.backend = server.server_port
        self.redis = port()

    def start_redis(self):
        proc = launch(self.stack, REDIS, "--port", str(self.redis), "--bind", "127.0.0.1",
                      "--save", "", "--appendonly", "no", "--dir", self.tmp)
        ready(proc, self.redis)
        return proc

    def gateway(self, policy="reject", timeout=300, pending=1, rate=0.1):
        addr = port()
        cfg = pathlib.Path(self.tmp, f"{addr}.yaml")
        cfg.write_text(f"""server: {{listen_host: 127.0.0.1, listen_port: {addr}, io_threads: 2, graceful_shutdown_ms: 100}}
redis: {{host: 127.0.0.1, port: {self.redis}, max_pending: {pending}}}
routes:
  - path_prefix: /limited/
    upstream: demo
    rate_limit: {{requests_per_second: 1000, burst: 100}}
    shared_rate_limit: {{enabled: true, requests_per_second: {rate}, burst: 4, timeout_ms: {timeout}, failure_policy: {policy}}}
  - {{path_prefix: /plain/, upstream: demo}}
upstreams:
  - {{name: demo, endpoints: ["127.0.0.1:{self.backend}"]}}
logging: {{level: critical}}
""")
        proc = launch(self.stack, BIN, "--config", str(cfg))
        ready(proc, addr)
        return addr, proc

    def test_shared_bucket(self):
        self.start_redis()
        nodes = [self.gateway()[0] for _ in range(2)]
        start = time.monotonic()
        for i in range(12):
            status, retry, body = get(nodes[i % 2], f"/limited/{i}?client={i}")
            if i < 4:
                self.assertEqual((status, body), (200, b"ok"))
            else:
                self.assertEqual(status, 429)
                self.assertGreaterEqual(int(retry), 1)
        self.assertLess(time.monotonic() - start, 10)
        for node in nodes:
            self.assertEqual(get(node, "/plain/test")[0], 200)
            self.assertIn(b'pulsegate_shared_limit_total{outcome="rejected"} 4\n', get(node, "/metrics")[2])

    def test_concurrent_debits_and_expiry(self):
        self.start_redis()
        nodes = [self.gateway(pending=16)[0] for _ in range(2)]
        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            results = list(pool.map(lambda i: get(nodes[i % 2], "/limited/a")[0], range(12)))
        self.assertCountEqual(results, [200] * 4 + [429] * 8)
        with socket.create_connection(("127.0.0.1", self.redis), timeout=2) as conn:
            conn.sendall(b"PTTL pulsegate:quota:config:/limited/\r\n")
            with conn.makefile("rb") as reply:
                ttl = int(reply.readline()[1:])
        self.assertTrue(30000 < ttl <= 40001, ttl)

    def test_refill_while_key_is_live(self):
        self.start_redis()
        node, _ = self.gateway(rate=2)
        start = time.monotonic()
        for _ in range(4):
            self.assertEqual(get(node, "/limited/b")[0], 200)
        self.assertEqual(get(node, "/limited/b")[:2], (429, "1"))
        while (status := get(node, "/limited/b")[0]) == 429:
            self.assertLess(time.monotonic() - start, 1.8)
            time.sleep(.025)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(time.monotonic() - start, .49)
        self.assertEqual(get(node, "/limited/b")[0], 429)

    def receive_command(self, conn):
        conn.settimeout(2)
        with conn.makefile("rb") as wire:
            self.assertEqual(wire.readline(), b"*6\r\n")
            parts = []
            for _ in range(6):
                size = wire.readline()
                self.assertTrue(size.startswith(b"$"))
                parts.append(wire.read(int(size[1:])))
                self.assertEqual(wire.read(2), b"\r\n")
        self.assertEqual(parts[0], b"EVAL")
        self.assertEqual(parts[2:4], [b"1", b"pulsegate:quota:config:/limited/"])

    def test_invalid_reply_is_not_admission(self):
        listener = self.stack.enter_context(socket.socket())
        listener.bind(("127.0.0.1", self.redis))
        listener.listen()
        listener.settimeout(3)
        addr, _ = self.gateway()
        with concurrent.futures.ThreadPoolExecutor(1) as executor:
            for reply in (b"-ERR bad key\r\n", b":0x\r\n", b":-1\r\n", b":" + b"0" * 128):
                future = executor.submit(get, addr, "/limited/a")
                with listener.accept()[0] as conn:
                    self.receive_command(conn)
                    conn.sendall(reply)
                    self.assertEqual(future.result()[0], 503)
        self.assertIn(b'outcome="error"} 4\n', get(addr, "/metrics")[2])

    def test_disconnect_and_recovery(self):
        proc = self.start_redis()
        strict, _ = self.gateway()
        local, _ = self.gateway("local")
        proc.terminate()
        proc.wait(timeout=3)
        self.assertEqual(get(strict, "/limited/x")[0], 503)
        self.assertEqual(get(local, "/limited/x")[0], 200)
        self.assertIn(b'outcome="error"} 1\n', get(strict, "/metrics")[2])
        self.assertIn(b'outcome="fallback"} 1\n', get(local, "/metrics")[2])
        self.start_redis()
        self.assertEqual(get(strict, "/limited/x")[0], 200)

    def test_timeout_capacity_and_shutdown(self):
        listener = self.stack.enter_context(socket.socket())
        listener.bind(("127.0.0.1", self.redis))
        listener.listen()
        listener.settimeout(3)
        for timeout in (500, 30000):
            addr, proc = self.gateway(timeout=timeout)
            with concurrent.futures.ThreadPoolExecutor(1) as executor:
                future = executor.submit(get, addr, "/limited/x")
                with listener.accept()[0] as conn:
                    self.receive_command(conn)
                    if timeout == 30000:
                        proc.terminate()
                        self.assertEqual(proc.wait(timeout=2), 0)
                        continue
                    self.assertEqual(get(addr, "/limited/y")[0], 503)
                    self.assertEqual(get(addr, "/livez")[0], 200)
                    self.assertEqual(get(addr, "/plain/z")[0], 200)
                    self.assertEqual(future.result()[0], 503)
                    self.assertEqual(conn.recv(1), b"")
                    metrics = get(addr, "/metrics")[2]
                    for outcome in ("busy", "timeout"):
                        self.assertIn(f'outcome="{outcome}"}} 1\n'.encode(), metrics)
                    self.assertIn(b"pulsegate_shared_limit_pending 0\n", metrics)
                    listener.setblocking(False)
                    with self.assertRaises(BlockingIOError):
                        listener.accept()
                    listener.settimeout(3)


if __name__ == "__main__":
    unittest.main()

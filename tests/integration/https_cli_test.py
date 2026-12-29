"""Downstream HTTPS acceptance at the real CLI, using only ephemeral keys and loopback."""
import contextlib
import http.client
import http.server
import json
import select
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path


BINARY, OPENSSL = sys.argv[1:3]
del sys.argv[1:3]
BODY = bytes(range(256)) * 517


def openssl(*args):
    subprocess.run([OPENSSL, *map(str, args)], stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=8)


def exchange(stream, method, path, host="localhost", body=b"", extra=()):
    fields = [("Host", host), ("Content-Length", str(len(body))), *extra]
    data = f"{method} {path} HTTP/1.1\r\n"
    data += "".join(f"{k}: {v}\r\n" for k, v in fields) + "\r\n"
    stream.sendall(data.encode("ascii") + body)
    response = http.client.HTTPResponse(stream, method=method)
    response.begin()
    with response:
        return response.status, dict(response.getheaders()), response.read()


class Probe(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        if self.path == "/healthz":
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/probe"):
            self.server.seen.append(self.headers)
        if self.path == "/probe/hold":
            self.server.entered.set()
            self.server.release.wait(5)
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        if self.command != "HEAD":
            if self.path == "/probe/cut":
                self.wfile.write(BODY[:49152])
                self.close_connection = True
            else:
                self.wfile.write(BODY)

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


class HttpsCliTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        cls.cert, cls.key = cls.root / "cert.pem", cls.root / "key.pem"
        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                "-keyout", cls.key, "-out", cls.cert)
        cls.context = cls.client()

    @classmethod
    def client(cls, alpn=("http/1.1",), trusted=True):
        ctx = ssl.create_default_context(cafile=str(cls.cert) if trusted else None)
        if alpn:
            ctx.set_alpn_protocols(list(alpn))
        return ctx

    def setUp(self):
        self.config = self.root / "gateway.yaml"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.proc = None

    def conf(self, *, tls=True, timeout=1000, maximum=8, extra="", key=None, cert=None):
        text = (f"server:\n  listen_host: 127.0.0.1\n  listen_port: {self.port}\n"
                f"  io_threads: 2\n  max_connections: {maximum}\n  graceful_shutdown_ms: 3000\n")
        if tls:
            text += ("  tls:\n"
                     f"    certificate_chain_file: {json.dumps(str(cert or self.cert))}\n"
                     f"    private_key_file: {json.dumps(str(key or self.key))}\n"
                     f"    handshake_timeout_ms: {timeout}\n")
        return text + "logging: {level: critical}\n" + extra

    def raw(self):
        return socket.create_connection(("127.0.0.1", self.port), timeout=3)

    def connect(self, ctx=None):
        with contextlib.ExitStack() as clean:
            raw = self.raw()
            clean.callback(raw.close)
            sock = (ctx or self.context).wrap_socket(raw, server_hostname="localhost",
                                                     suppress_ragged_eofs=False)
            clean.pop_all()
            return sock

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3)
                self.fail("gateway missed graceful shutdown deadline")
        stderr = self.proc.stderr.read().decode(errors="replace")
        self.proc.stderr.close()
        self.assertEqual(self.proc.returncode, 0, stderr)

    def start(self, *, tls=True, **options):
        self.config.write_text(self.conf(tls=tls, **options))
        self.proc = subprocess.Popen([BINARY, "--config", str(self.config)],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE)
        self.addCleanup(self.stop)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.proc.poll() is None:
            try:
                with (self.connect() if tls else self.raw()) as s:
                    self.assertEqual(exchange(s, "GET", "/healthz")[2], b"ok\n")
                    if tls:
                        s.unwrap().close()
                return
            except (ConnectionRefusedError, ConnectionResetError, ssl.SSLEOFError):
                time.sleep(0.015)
        self.fail("gateway failed to start")

    def backend(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Probe)
        server.seen, server.entered, server.release = [], threading.Event(), threading.Event()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.release.set)
        return server

    @staticmethod
    def routes(backend, origin):
        return (f"upstreams:\n  - name: fixture\n    public_authority: {origin}\n"
                f"    endpoints: ['127.0.0.1:{backend.server_port}']\n"
                "routes:\n  - {path_prefix: /probe, upstream: fixture}\n")

    def test_startup_and_config_check_fail_closed(self):
        bad = self.root / "wrong-key.pem"
        openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", bad)
        encrypted = self.root / "encrypted.pem"
        openssl("pkey", "-in", self.key, "-aes-256-cbc", "-passout", "pass:synthetic-test-only",
                "-out", encrypted)
        junk = self.root / "not-a-pem"
        junk.write_text("not a certificate")
        cases = [(self.conf(cert=self.root / "missing"), "certificate_chain_file"),
                 (self.conf(cert=junk), "certificate_chain_file"),
                 (self.conf(key=bad), "private_key_file"),
                 (self.conf(key=encrypted), "private_key_file"),
                 (self.conf(timeout=0), "handshake_timeout_ms"),
                 (self.conf(timeout=60001), "handshake_timeout_ms"),
                 ("server: {tls: null}", "server.tls"),
                 ("server: {tls: {}}", "server.tls"),
                 ("server: {tls: {typo: yes}}", "unknown TLS field")]
        for config, err in cases:
            for action in ("--check-config", "--config"):
                with self.subTest(action=action, err=err):
                    self.config.write_text(config)
                    result = subprocess.run([BINARY, action, str(self.config)],
                                            stdin=subprocess.DEVNULL, capture_output=True, timeout=3)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(err, result.stderr.decode())
                    self.assertNotIn(b"PRIVATE KEY", result.stderr)
        self.config.write_text(self.conf())
        subprocess.run([BINARY, "--check-config", str(self.config)], check=True, timeout=3)

    def test_leaf_validity_window(self):
        # OpenSSL ca supports explicit dates on both OpenSSL 3.0 and newer.
        root = self.root
        (root / "index").touch()
        (root / "serial").write_text("01\n")
        policy = root / "ca.cnf"
        policy.write_text(
            "[ca]\ndefault_ca=local\n[local]\n"
            f"database={root}/index\nserial={root}/serial\nnew_certs_dir={root}\n"
            f"certificate={self.cert}\nprivate_key={self.key}\ndefault_md=sha256\n"
            "policy=subject\nunique_subject=no\n[subject]\ncommonName=supplied\n")
        csr = root / "leaf.csr"
        openssl("req", "-new", "-key", self.key, "-subj", "/CN=validity-test", "-out", csr)
        for name, begin, end in (("expired", "20000101000000Z", "20000102000000Z"),
                                 ("future", "20990101000000Z", "20990102000000Z")):
            cert = root / (name + ".pem")
            openssl("ca", "-batch", "-config", policy, "-in", csr, "-out", cert,
                    "-notext", "-startdate", begin, "-enddate", end)
            self.config.write_text(self.conf(cert=cert))
            for action in ("--check-config", "--config"):
                result = subprocess.run([BINARY, action, str(self.config)], capture_output=True,
                                        stdin=subprocess.DEVNULL, timeout=3)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"not currently valid", result.stderr)

    def test_tls_negotiation_trust_and_plaintext_rejection(self):
        self.start()
        for protocols, expected in [(("h2", "http/1.1"), "http/1.1"), ((), None)]:
            ctx = self.client(protocols)
            ctx.maximum_version = ssl.TLSVersion.TLSv1_2
            with self.connect(ctx) as s:
                self.assertEqual(s.version(), "TLSv1.2")
                self.assertEqual(s.selected_alpn_protocol(), expected)
                self.assertEqual(exchange(s, "GET", "/readyz")[2], b"ready\n")
                s.unwrap().close()
        modern = self.client()
        modern.minimum_version = ssl.TLSVersion.TLSv1_3
        with self.connect(modern) as s:
            self.assertEqual(s.version(), "TLSv1.3")
            s.unwrap().close()
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.connect(self.client(trusted=False))
        with self.assertRaises(ssl.SSLError):
            self.connect(self.client(("h2",)))
        with self.raw() as plain:
            plain.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
            try:
                self.assertNotIn(b"HTTP/", plain.recv(256))
            except ConnectionResetError:
                pass

    def test_keepalive_proxy_head_trusted_origin_and_clean_close(self):
        backend = self.backend()
        self.start(extra=self.routes(backend, "gateway.test"))
        with self.connect() as s:
            extra = (("X-Forwarded-Proto", "http"), ("X_Forwarded_Host", "evil.test"),
                     ("Forwarded", "host=evil.test"), ("X-Forwarded-For", "192.0.2.1"))
            status, proxy_headers, body = exchange(s, "GET", "/probe/data", "GATEWAY.TEST:443", extra=extra)
            self.assertEqual((status, body), (200, BODY))
            framing = {key.lower(): value for key, value in proxy_headers.items()}
            self.assertEqual(framing.get("content-length"), str(len(BODY)))
            self.assertNotIn("transfer-encoding", framing)
            status, headers, body = exchange(s, "HEAD", "/probe/data", "gateway.test")
            self.assertEqual((status, body), (200, b""))
            self.assertIn(str(len(BODY)), headers.values())
            self.assertEqual(exchange(s, "GET", "/probe/data", "gateway.test:80")[0], 400)
            self.assertEqual(len(backend.seen), 2)
            headers = backend.seen[0]
            for key, value in [("X-Forwarded-Proto", "https"), ("X-Forwarded-Host", "gateway.test"),
                               ("X-Forwarded-For", "127.0.0.1")]:
                self.assertEqual(headers.get_all(key), [value])
            self.assertIsNone(headers.get("Forwarded"))
            self.assertIsNone(headers.get("X_Forwarded_Host"))
        with self.connect() as s:
            binary = b"one\0two\xff"
            self.assertEqual(exchange(s, "POST", "/echo", body=binary,
                                      extra=(("Connection", "close"),))[2], binary)
            # suppress_ragged_eofs=False: b"" is a TLS close_notify, not bare TCP EOF.
            self.assertEqual(s.recv(1), b"")
            s.unwrap().close()

    def test_explicit_nondefault_tls_origin(self):
        backend = self.backend()
        self.start(extra=self.routes(backend, "gateway.test:80"))
        with self.connect() as s:
            self.assertEqual(exchange(s, "GET", "/probe/data", "gateway.test:80")[2], BODY)
            self.assertEqual(exchange(s, "GET", "/probe/data", "gateway.test")[0], 400)
        self.assertEqual(backend.seen[0].get("X-Forwarded-Host"), "gateway.test:80")

    def test_http_without_tls_remains_plain_http(self):
        backend = self.backend()
        self.start(tls=False, extra=self.routes(backend, "gateway.test:80"))
        with self.raw() as s:
            self.assertEqual(exchange(s, "GET", "/probe/data", "gateway.test")[2], BODY)
        self.assertEqual(backend.seen[0].get("X-Forwarded-Proto"), "http")
        self.assertEqual(backend.seen[0].get("X-Forwarded-Host"), "gateway.test")

    def unfinished_handshake(self):
        # Send a real ClientHello but don't send the final client flight. Reading
        # server handshake bytes proves admission before we attempt a second socket.
        incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        client = self.context.wrap_bio(incoming, outgoing, server_hostname="localhost")
        with self.assertRaises(ssl.SSLWantReadError):
            client.do_handshake()
        raw = self.raw()
        self.addCleanup(raw.close)
        raw.sendall(outgoing.read())
        self.assertTrue(raw.recv(16384), "no server handshake flight")
        return raw

    def test_handshake_shares_capacity_and_times_out(self):
        self.start(timeout=750, maximum=1)
        held = self.unfinished_handshake()
        with self.assertRaises((ConnectionResetError, ssl.SSLEOFError)):
            self.connect()
        while held.recv(16384):
            pass
        with self.connect() as s:
            status, _, metrics = exchange(s, "GET", "/metrics")
            self.assertEqual(status, 200)
            self.assertIn(b'pulsegate_rejected_connections_total{reason="resource_limit"} 1', metrics)

    def test_close_notify_wait_is_bounded(self):
        self.start(maximum=1)
        with self.connect() as s:
            self.assertEqual(exchange(s, "GET", "/healthz", extra=(("Connection", "close"),))[2],
                             b"ok\n")
            # Stop TLS processing without replying to close_notify. The connection
            # still counts until bounded shutdown forces the raw socket closed.
            with socket.socket(fileno=s.detach()) as raw:
                raw.settimeout(3)
                with self.assertRaises((ConnectionResetError, ssl.SSLEOFError)):
                    self.connect()
                while raw.recv(16384):
                    pass
        with self.connect() as s:
            self.assertEqual(exchange(s, "GET", "/healthz")[2], b"ok\n")

    def test_sigterm_drops_incomplete_handshake_before_long_deadline(self):
        self.start(timeout=60000)
        self.unfinished_handshake()
        self.proc.terminate()
        self.assertEqual(self.proc.wait(timeout=2), 0)

    def test_upstream_cut_never_completes_as_clean_tls_or_second_http_response(self):
        backend = self.backend()
        self.start(extra=self.routes(backend, "gateway.test"))
        with self.connect() as s:
            s.sendall(b"GET /probe/cut HTTP/1.1\r\nHost: gateway.test\r\n\r\n")
            raw = bytearray()
            with self.assertRaises(ssl.SSLEOFError):
                while True:
                    part = s.recv(8192)
                    if not part:
                        self.fail("truncated response received an orderly TLS EOF")
                    raw.extend(part)
            head, body = bytes(raw).split(b"\r\n\r\n", 1)
            self.assertTrue(head.startswith(b"HTTP/1.1 200 "))
            self.assertIn(f"content-length: {len(BODY)}".encode(), head.lower())
            self.assertEqual(body, BODY[:49152])
        self.assertEqual(len(backend.seen), 1)

    def test_truncated_request_is_not_dispatched(self):
        backend = self.backend()
        self.start(extra=self.routes(backend, "gateway.test"))
        with self.connect() as s:
            s.sendall(b"GET /probe/partial HTTP/1.1\r\nHost: gateway.test\r\nContent-Length: 5\r\n\r\nxx")
            # Transport FIN without TLS close_notify; there is no complete request.
            socket.socket(fileno=s.detach()).close()
        with self.connect() as s:
            self.assertEqual(exchange(s, "GET", "/probe/valid", "gateway.test")[2], BODY)
        self.assertEqual(len(backend.seen), 1)

    def test_inflight_proxy_drains_with_intact_body(self):
        backend = self.backend()
        self.start(extra=self.routes(backend, "gateway.test"))
        with self.connect() as s:
            s.sendall(b"GET /probe/hold HTTP/1.1\r\nHost: gateway.test\r\n\r\n")
            self.assertTrue(backend.entered.wait(2))
            self.proc.terminate()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                try:
                    self.raw().close()
                except ConnectionRefusedError:
                    break
                except ConnectionResetError:
                    # Closing the acceptor can reset a connection racing with shutdown.
                    # A reset alone is not proof the listener has stopped: keep probing
                    # until a new connection is refused or the deadline expires.
                    pass
                time.sleep(0.01)
            else:
                self.fail("listener did not stop accepting on drain")
            self.assertIsNone(self.proc.poll(), "gateway exited before the held upstream reply")
            backend.release.set()
            with http.client.HTTPResponse(s) as response:
                response.begin()
                self.assertEqual((response.status, response.read()), (200, BODY))
            self.assertEqual(s.recv(1), b"")
            s.unwrap().close()
        self.assertEqual(self.proc.wait(timeout=3), 0)

    def test_reload_tls_policy_requires_restart_keeps_http_over_tls(self):
        self.start()
        self.config.write_text(self.conf(tls=False))
        self.proc.send_signal(signal.SIGHUP)
        ready, _, _ = select.select([self.proc.stderr], [], [], 2)
        self.assertTrue(ready, "no reload acknowledgement")
        self.assertIn(b"requires restart: server.tls", self.proc.stderr.readline())
        with self.connect() as s:
            self.assertEqual(exchange(s, "GET", "/healthz")[2], b"ok\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)

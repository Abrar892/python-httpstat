"""Fixtures: a local plain-HTTP server and a local TLS server.

Both bind to 127.0.0.1 on an ephemeral port, so the suite never touches
the network. The TLS server uses a self-signed certificate generated with
openssl at session start.
"""

from __future__ import annotations

import json
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

BIG_BODY = b"x" * 100_000


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # silence the test server
        pass

    def _send(self, status: int, body: bytes = b"", headers: dict | None = None):
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # client went away (e.g. a timeout test) — not our problem

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_HEAD(self):
        self._handle()

    def _handle(self):
        if self.path == "/ok":
            self._send(200, b"hello world", {"X-Test": "yes"})
        elif self.path == "/redirect":
            self._send(302, b"", {"Location": "/ok"})
        elif self.path == "/redirect2":
            self._send(302, b"", {"Location": "/redirect"})
        elif self.path == "/loop":
            self._send(302, b"", {"Location": "/loop"})
        elif self.path == "/slow":
            time.sleep(0.35)
            self._send(200, b"slow")
        elif self.path == "/echo":
            body = self._read_body()
            payload = {
                "method": self.command,
                "headers": dict(self.headers),
                "body": body.decode("utf-8", "replace"),
            }
            data = json.dumps(payload).encode()
            self._send(200, data, {"Content-Type": "application/json"})
        elif self.path == "/chunked":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                for chunk in (b"chunk", b"ed-", b"body"):
                    self.wfile.write(f"{len(chunk):X}\r\n".encode())
                    self.wfile.write(chunk + b"\r\n")
                self.wfile.write(b"0\r\n\r\n")
        elif self.path == "/notfound":
            self._send(404, b"nope")
        elif self.path == "/error":
            self._send(500, b"boom")
        elif self.path == "/big":
            self._send(200, BIG_BODY)
        elif self.path == "/post303":
            self._send(303, b"", {"Location": "/echo"})
        elif self.path == "/abs-redirect":
            port = self.server.server_address[1]
            self._send(302, b"", {"Location": f"http://127.0.0.1:{port}/ok"})
        else:
            self._send(404, b"unknown route")


def _serve(server: ThreadingHTTPServer) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


@pytest.fixture(scope="session")
def http_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    _serve(server)
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="session")
def base_url(http_server):
    port = http_server.server_address[1]
    return f"http://127.0.0.1:{port}"


@pytest.fixture(scope="session")
def tls_cert(tmp_path_factory):
    """Self-signed cert for 127.0.0.1, or None when openssl is missing."""
    import shutil

    if shutil.which("openssl") is None:
        return None
    directory = tmp_path_factory.mktemp("tls")
    cert, key = directory / "cert.pem", directory / "key.pem"
    proc = subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(cert), "-days", "1",
            "-subj", "/CN=127.0.0.1",
            "-addext", "subjectAltName=IP:127.0.0.1",
        ],
        capture_output=True,
        timeout=60,
    )
    if proc.returncode != 0:
        return None
    return cert, key


@pytest.fixture(scope="session")
def tls_server(tls_cert):
    if tls_cert is None:
        pytest.skip("openssl unavailable — TLS tests skipped")
    cert, key = tls_cert
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    _serve(server)
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="session")
def tls_url(tls_server):
    port = tls_server.server_address[1]
    return f"https://127.0.0.1:{port}"

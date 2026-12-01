"""Hand-rolled HTTP/1.1 client that times every phase of a request.

The client deliberately uses raw sockets instead of ``urllib``: only by
owning the socket can we separate DNS resolution, TCP connect, the TLS
handshake, time-to-first-byte and the body transfer into distinct
measurements. Everything else — header parsing, chunked transfer decoding,
redirect following — is implemented here too, so the package has zero
runtime dependencies.
"""

from __future__ import annotations

import socket
import ssl
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

__all__ = ["fetch", "Result", "Hop", "Timing", "HttpStatError"]

USER_AGENT = "httpstat/1.0"
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_BODY_BYTES = 50 * 1024 * 1024


class HttpStatError(Exception):
    """A transport-level failure. ``kind`` names the phase that failed."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass
class Timing:
    """Per-phase durations in milliseconds (``None`` = phase did not run)."""

    dns_ms: float | None = None
    connect_ms: float | None = None
    tls_ms: float | None = None
    ttfb_ms: float | None = None
    total_ms: float | None = None

    def as_dict(self) -> dict[str, float | None]:
        return {
            "dns_ms": self.dns_ms,
            "connect_ms": self.connect_ms,
            "tls_ms": self.tls_ms,
            "ttfb_ms": self.ttfb_ms,
            "total_ms": self.total_ms,
        }


@dataclass
class Hop:
    """One request/response round trip (one step of a redirect chain)."""

    url: str
    status: int | None
    reason: str
    headers: dict[str, str] = field(default_factory=dict)
    timing: Timing = field(default_factory=Timing)
    body_size: int = 0

    def header(self, name: str) -> str | None:
        """Case-insensitive header lookup."""
        wanted = name.lower()
        for key, value in self.headers.items():
            if key.lower() == wanted:
                return value
        return None

    def as_dict(self) -> dict:
        return {
            "url": self.url,
            "status": self.status,
            "reason": self.reason,
            "headers": dict(self.headers),
            "timing_ms": self.timing.as_dict(),
            "body_size": self.body_size,
        }


@dataclass
class Result:
    """The outcome of :func:`fetch`: the whole redirect chain + final body."""

    method: str
    hops: list[Hop] = field(default_factory=list)
    body: bytes = b""
    error: str | None = None

    @property
    def final(self) -> Hop | None:
        return self.hops[-1] if self.hops else None

    @property
    def status(self) -> int | None:
        return self.final.status if self.final else None

    @property
    def total_ms(self) -> float | None:
        if not self.hops:
            return None
        return sum(h.timing.total_ms or 0.0 for h in self.hops)

    def as_dict(self) -> dict:
        return {
            "method": self.method,
            "status": self.status,
            "total_ms": self.total_ms,
            "error": self.error,
            "hops": [h.as_dict() for h in self.hops],
            "body_size": len(self.body),
        }


def _read_headers(fp) -> tuple[int, str, dict[str, str]]:
    """Read a status line + headers from a buffered socket file."""
    status_line = fp.readline(65536)
    if not status_line:
        raise HttpStatError("protocol", "server closed the connection")
    parts = status_line.decode("iso-8859-1").strip().split(" ", 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/"):
        raise HttpStatError("protocol", f"malformed status line: {status_line!r}")
    try:
        status = int(parts[1])
    except ValueError:
        raise HttpStatError("protocol", f"malformed status code: {parts[1]!r}") from None
    reason = parts[2] if len(parts) > 2 else ""
    headers: dict[str, str] = {}
    while True:
        line = fp.readline(65536)
        if line in (b"\r\n", b"\n", b""):
            break
        text = line.decode("iso-8859-1").rstrip("\r\n")
        if ":" not in text:
            raise HttpStatError("protocol", f"malformed header line: {text!r}")
        name, value = text.split(":", 1)
        name, value = name.strip(), value.strip()
        if name in headers:
            headers[name] = headers[name] + ", " + value
        else:
            headers[name] = value
    return status, reason, headers


def _read_body(fp, headers: dict[str, str]) -> bytes:
    """Read the response body honouring chunked encoding / Content-Length."""
    lowered = {k.lower(): v for k, v in headers.items()}
    body = bytearray()
    if lowered.get("transfer-encoding", "").lower().endswith("chunked"):
        while True:
            size_line = fp.readline(65536).decode("iso-8859-1").strip()
            size_str = size_line.split(";", 1)[0].strip()
            try:
                size = int(size_str, 16)
            except ValueError:
                raise HttpStatError("protocol", f"bad chunk size: {size_str!r}") from None
            if size == 0:
                # Consume trailers up to the blank line.
                while fp.readline(65536) not in (b"\r\n", b"\n", b""):
                    pass
                break
            chunk = fp.read(size)
            if len(chunk) < size:
                raise HttpStatError("protocol", "chunked body truncated")
            body += chunk
            if len(body) > MAX_BODY_BYTES:
                raise HttpStatError("protocol", "response body exceeds 50 MiB cap")
            fp.read(2)  # trailing CRLF after the chunk
    elif "content-length" in lowered:
        try:
            remaining = int(lowered["content-length"])
        except ValueError:
            raise HttpStatError("protocol", "bad Content-Length header") from None
        while remaining > 0:
            chunk = fp.read(min(65536, remaining))
            if not chunk:
                raise HttpStatError("protocol", "body shorter than Content-Length")
            body += chunk
            remaining -= len(chunk)
            if len(body) > MAX_BODY_BYTES:
                raise HttpStatError("protocol", "response body exceeds 50 MiB cap")
    else:
        # No framing: read until the server closes the connection.
        while True:
            chunk = fp.read(65536)
            if not chunk:
                break
            body += chunk
            if len(body) > MAX_BODY_BYTES:
                raise HttpStatError("protocol", "response body exceeds 50 MiB cap")
    return bytes(body)


def _single_request(
    url: str,
    method: str,
    headers: dict[str, str],
    data: bytes | None,
    timeout: float,
    verify: bool,
) -> tuple[Hop, bytes]:
    """One HTTP round trip with per-phase timing. No redirect following."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise HttpStatError("url", f"unsupported scheme: {parsed.scheme!r}")
    host = parsed.hostname
    if not host:
        raise HttpStatError("url", f"no host in URL: {url!r}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    is_tls = parsed.scheme == "https"
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query

    timing = Timing()
    request_start = time.monotonic()

    # --- DNS ---------------------------------------------------------------
    started = time.monotonic()
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise HttpStatError("dns", f"cannot resolve {host}: {exc}") from None
    timing.dns_ms = (time.monotonic() - started) * 1000

    # --- TCP connect -------------------------------------------------------
    started = time.monotonic()
    sock: socket.socket | None = None
    last_error: OSError | None = None
    for family, socktype, proto, _canon, sockaddr in infos:
        try:
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(timeout)
            sock.connect(sockaddr)
            break
        except OSError as exc:  # pragma: no cover - exercised via refused port
            last_error = exc
            if sock is not None:
                sock.close()
            sock = None
    if sock is None:
        raise HttpStatError("connect", f"cannot connect to {host}:{port}: {last_error}")
    timing.connect_ms = (time.monotonic() - started) * 1000

    # --- TLS handshake -----------------------------------------------------
    stream: socket.socket = sock
    if is_tls:
        context = (
            ssl.create_default_context()
            if verify
            else ssl._create_unverified_context()
        )
        started = time.monotonic()
        try:
            stream = context.wrap_socket(sock, server_hostname=host)
        except ssl.SSLError as exc:
            sock.close()
            raise HttpStatError("tls", f"TLS handshake failed: {exc}") from None
        except OSError as exc:
            sock.close()
            raise HttpStatError("tls", f"TLS handshake failed: {exc}") from None
        timing.tls_ms = (time.monotonic() - started) * 1000

    try:
        request_lines = [
            f"{method} {path} HTTP/1.1",
            f"Host: {host}" + (f":{port}" if parsed.port else ""),
            f"User-Agent: {headers.pop('User-Agent', USER_AGENT)}",
            "Accept: */*",
            "Connection: close",
        ]
        if data is not None:
            request_lines.append(f"Content-Length: {len(data)}")
        for name, value in headers.items():
            request_lines.append(f"{name}: {value}")
        request = ("\r\n".join(request_lines) + "\r\n\r\n").encode("iso-8859-1")
        if data is not None:
            request += data

        sent_at = time.monotonic()
        try:
            stream.sendall(request)
        except socket.timeout:
            raise HttpStatError("timeout", "timed out while sending the request") from None
        except OSError as exc:
            raise HttpStatError("connect", f"failed to send request: {exc}") from None

        fp = stream.makefile("rb")
        try:
            try:
                status, reason, resp_headers = _read_headers(fp)
            except socket.timeout:
                raise HttpStatError("timeout", "timed out waiting for response") from None
            # The status line only returns once the first bytes have arrived,
            # so this is the moment the server started responding.
            timing.ttfb_ms = (time.monotonic() - sent_at) * 1000
            # HEAD responses carry no body by definition, even though the
            # headers announce a Content-Length for the would-be GET body.
            body = b"" if method == "HEAD" else _read_body(fp, resp_headers)
        finally:
            fp.close()
        timing.total_ms = (time.monotonic() - request_start) * 1000
    except socket.timeout:
        raise HttpStatError("timeout", f"timed out after {timeout:g}s") from None
    finally:
        stream.close()

    hop = Hop(
        url=url,
        status=status,
        reason=reason,
        headers=resp_headers,
        timing=timing,
        body_size=len(body),
    )
    return hop, body


def fetch(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: float = 10.0,
    max_redirects: int = 5,
    verify: bool = True,
) -> Result:
    """Fetch *url*, following redirects, and time every phase.

    Returns a :class:`Result` whose ``hops`` list holds one entry per
    request in the redirect chain. Transport failures raise
    :class:`HttpStatError`; HTTP error statuses (4xx/5xx) are returned
    normally — a status is data, not a failure.
    """
    method = method.upper()
    req_headers = dict(headers or {})
    hops: list[Hop] = []
    current_url = url
    current_method = method
    current_data = data
    body = b""

    for _ in range(max_redirects + 1):
        hop, body = _single_request(
            current_url, current_method, dict(req_headers), current_data, timeout, verify
        )
        hops.append(hop)
        location = hop.header("Location")
        if hop.status in REDIRECT_STATUSES and location:
            if len(hops) > max_redirects:
                raise HttpStatError(
                    "redirect",
                    f"too many redirects (>{max_redirects}) at {current_url}",
                )
            current_url = urljoin(current_url, location)
            if hop.status == 303:
                # 303: the redirect target is always fetched with GET.
                current_method, current_data = "GET", None
            continue
        return Result(method=method, hops=hops, body=body)

    # Unreachable: the loop returns or raises on every iteration.
    raise HttpStatError("redirect", "redirect handling fell through")  # pragma: no cover

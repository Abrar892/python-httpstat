"""Tests for the raw-socket HTTP client: timing, redirects, bodies, errors."""

import json

import pytest

from httpstat import HttpStatError, fetch


def test_get_ok_status_body_and_headers(base_url):
    result = fetch(f"{base_url}/ok")
    assert result.status == 200
    assert result.body == b"hello world"
    assert result.final.header("X-Test") == "yes"
    assert result.final.header("x-test") == "yes"  # case-insensitive lookup
    assert len(result.hops) == 1
    assert result.method == "GET"


def test_timing_phases_are_populated_and_ordered(base_url):
    result = fetch(f"{base_url}/ok")
    t = result.final.timing
    assert t.dns_ms is not None and t.dns_ms >= 0
    assert t.connect_ms is not None and t.connect_ms >= 0
    assert t.ttfb_ms is not None and t.ttfb_ms >= 0
    assert t.total_ms is not None and t.total_ms >= 0
    # Phases are additive: total covers DNS + TCP + server wait + body.
    assert t.total_ms >= t.ttfb_ms + t.dns_ms + t.connect_ms
    assert t.tls_ms is None  # plain HTTP has no TLS phase
    assert result.total_ms == pytest.approx(t.total_ms)


def test_slow_endpoint_ttfb_reflects_server_delay(base_url):
    result = fetch(f"{base_url}/slow")
    assert result.status == 200
    # The server sleeps 350 ms before responding; TTFB must show most of it.
    assert result.final.timing.ttfb_ms >= 300


def test_redirect_chain_followed_and_recorded(base_url):
    result = fetch(f"{base_url}/redirect2")
    assert result.status == 200
    assert result.body == b"hello world"
    assert len(result.hops) == 3
    assert [h.status for h in result.hops] == [302, 302, 200]
    assert result.hops[0].url == f"{base_url}/redirect2"
    assert result.hops[-1].url == f"{base_url}/ok"


def test_relative_redirect_resolved(base_url):
    result = fetch(f"{base_url}/redirect")
    assert result.status == 200
    assert result.hops[-1].url == f"{base_url}/ok"


def test_absolute_redirect_followed(base_url):
    result = fetch(f"{base_url}/abs-redirect")
    assert result.status == 200
    assert len(result.hops) == 2


def test_redirect_loop_raises(base_url):
    with pytest.raises(HttpStatError) as excinfo:
        fetch(f"{base_url}/loop", max_redirects=3)
    assert excinfo.value.kind == "redirect"


def test_max_redirects_zero_refuses_first_redirect(base_url):
    with pytest.raises(HttpStatError) as excinfo:
        fetch(f"{base_url}/redirect", max_redirects=0)
    assert excinfo.value.kind == "redirect"


def test_303_converts_post_to_get(base_url):
    result = fetch(f"{base_url}/post303", method="POST", data=b"payload")
    assert result.status == 200
    assert len(result.hops) == 2
    echoed = json.loads(result.body)
    assert echoed["method"] == "GET"
    assert echoed["body"] == ""


def test_post_body_and_headers_echoed(base_url):
    result = fetch(
        f"{base_url}/echo",
        method="POST",
        data=b"hello",
        headers={"X-Custom": "abc"},
    )
    echoed = json.loads(result.body)
    assert echoed["method"] == "POST"
    assert echoed["body"] == "hello"
    assert echoed["headers"]["X-Custom"] == "abc"


def test_head_request_has_no_body(base_url):
    result = fetch(f"{base_url}/ok", method="HEAD")
    assert result.status == 200
    assert result.body == b""


def test_404_and_500_are_returned_not_raised(base_url):
    assert fetch(f"{base_url}/notfound").status == 404
    assert fetch(f"{base_url}/error").status == 500


def test_chunked_body_is_reassembled(base_url):
    result = fetch(f"{base_url}/chunked")
    assert result.status == 200
    assert result.body == b"chunked-body"


def test_large_body_size_recorded(base_url):
    result = fetch(f"{base_url}/big")
    assert result.status == 200
    assert len(result.body) == 100_000
    assert result.final.body_size == 100_000


def test_connection_refused_reports_connect_kind(base_url):
    # Port 1 on loopback is (practically) never listening.
    with pytest.raises(HttpStatError) as excinfo:
        fetch("http://127.0.0.1:1/", timeout=2)
    assert excinfo.value.kind == "connect"


def test_unresolvable_host_reports_dns_kind(monkeypatch):
    # This sandbox's resolver answers every name (wildcard sink), so force
    # the failure at the seam instead of relying on a real NXDOMAIN.
    import socket

    def _fail(*args, **kwargs):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", _fail)
    with pytest.raises(HttpStatError) as excinfo:
        fetch("http://nonexistent.invalid/", timeout=5)
    assert excinfo.value.kind == "dns"


def test_unsupported_scheme_rejected():
    with pytest.raises(HttpStatError) as excinfo:
        fetch("ftp://example.com/file")
    assert excinfo.value.kind == "url"


def test_missing_host_rejected():
    with pytest.raises(HttpStatError) as excinfo:
        fetch("http:///no-host")
    assert excinfo.value.kind == "url"


def test_timeout_reports_timeout_kind(base_url):
    with pytest.raises(HttpStatError) as excinfo:
        fetch(f"{base_url}/slow", timeout=0.1)
    assert excinfo.value.kind == "timeout"


def test_tls_timing_populated_when_no_verify(tls_url):
    result = fetch(f"{tls_url}/ok", verify=False)
    assert result.status == 200
    t = result.final.timing
    assert t.tls_ms is not None and t.tls_ms >= 0
    # Total covers every phase: DNS + TCP + TLS + server wait + body.
    assert t.total_ms >= (
        (t.dns_ms or 0) + (t.connect_ms or 0) + (t.tls_ms or 0) + (t.ttfb_ms or 0)
    )


def test_tls_verify_fails_on_self_signed(tls_url):
    with pytest.raises(HttpStatError) as excinfo:
        fetch(f"{tls_url}/ok", verify=True)
    assert excinfo.value.kind == "tls"


def test_result_dict_shape(base_url):
    result = fetch(f"{base_url}/redirect")
    payload = result.as_dict()
    assert payload["method"] == "GET"
    assert payload["status"] == 200
    assert len(payload["hops"]) == 2
    hop = payload["hops"][0]
    assert hop["status"] == 302
    assert set(hop["timing_ms"]) == {
        "dns_ms", "connect_ms", "tls_ms", "ttfb_ms", "total_ms",
    }

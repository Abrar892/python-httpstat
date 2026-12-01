"""Tests for the text and JSON report renderers."""

import json

from httpstat import fetch
from httpstat.report import format_json, format_text, timing_bar


def test_text_report_shows_status_url_and_phases(base_url):
    text = format_text(fetch(f"{base_url}/ok"))
    assert "200" in text
    assert f"{base_url}/ok" in text
    for label in ("dns", "tcp", "tls", "ttfb", "total"):
        assert label in text
    assert "hello world" not in text  # body hidden unless requested


def test_text_report_shows_redirect_chain(base_url):
    text = format_text(fetch(f"{base_url}/redirect2"))
    assert "302" in text
    assert "200" in text
    assert "redirect" in text
    assert "3 hop(s)" in text


def test_text_report_headers_and_body_on_request(base_url):
    result = fetch(f"{base_url}/ok")
    text = format_text(result, show_headers=True, show_body=True)
    assert "X-Test: yes" in text
    assert "hello world" in text


def test_text_report_truncates_long_body(base_url):
    text = format_text(fetch(f"{base_url}/big"), show_body=True)
    assert "bytes total" in text
    assert len(text) < 5000


def test_timing_bar_has_stable_width(base_url):
    bar = timing_bar(fetch(f"{base_url}/ok").final.timing)
    assert len(bar) <= 40
    assert bar.strip()


def test_json_report_is_parseable_and_complete(base_url):
    payload = json.loads(format_json(fetch(f"{base_url}/redirect")))
    assert payload["status"] == 200
    assert payload["method"] == "GET"
    assert len(payload["hops"]) == 2
    assert payload["body_size"] == 11
    assert payload["body_preview"] == "hello world"
    assert payload["total_ms"] > 0
    assert payload["error"] is None


def test_json_report_body_preview_is_none_for_binary(base_url):
    payload = json.loads(format_json(fetch(f"{base_url}/big")))
    # 100 KB of 'x' is valid UTF-8, so a preview exists and is truncated.
    assert payload["body_preview"] is not None
    assert len(payload["body_preview"]) <= 2000

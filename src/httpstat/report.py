"""Text and JSON rendering for :class:`httpstat.client.Result`."""

from __future__ import annotations

import json

from .client import Result

_BAR_WIDTH = 40


def _fmt_ms(value: float | None) -> str:
    if value is None:
        return "  —  "
    if value < 1:
        return f"{value * 1000:.0f} µs"
    if value < 1000:
        return f"{value:.1f} ms"
    return f"{value / 1000:.2f} s"


def timing_bar(timing) -> str:
    """ASCII waterfall bar: dns | tcp | tls | wait | body, scaled to total.

    The phases are additive: total = dns + tcp + tls + ttfb(wait) + body.
    """
    phases = [
        ("dns", timing.dns_ms or 0.0),
        ("tcp", timing.connect_ms or 0.0),
        ("tls", timing.tls_ms or 0.0),
        ("wait", timing.ttfb_ms or 0.0),
        ("body", max((timing.total_ms or 0.0) - (timing.dns_ms or 0.0)
                     - (timing.connect_ms or 0.0) - (timing.tls_ms or 0.0)
                     - (timing.ttfb_ms or 0.0), 0.0)),
    ]
    total = sum(value for _, value in phases) or 1.0
    chars = "▁▂▃▄▅▆▇█"
    bar = ""
    for name, value in phases:
        width = max(1, round(value / total * _BAR_WIDTH)) if value > 0 else 0
        glyph = {"dns": "░", "tcp": "▒", "tls": "▓", "wait": "█", "body": "▌"}[name]
        bar += glyph * width
    return bar[:_BAR_WIDTH]


def format_text(result: Result, *, show_headers: bool = False,
                show_body: bool = False) -> str:
    """Human-readable report: one block per hop, then a summary."""
    lines: list[str] = []
    lines.append(f"{result.method} {result.hops[0].url if result.hops else ''}")
    lines.append("")

    for index, hop in enumerate(result.hops):
        marker = "↳ " if index else "→ "
        status = f"{hop.status} {hop.reason}".strip() if hop.status else "no response"
        lines.append(f"{marker}{status}  {hop.url}")
        t = hop.timing
        lines.append(
            "   dns {:>8}   tcp {:>8}   tls {:>8}   ttfb {:>8}   total {:>8}".format(
                _fmt_ms(t.dns_ms), _fmt_ms(t.connect_ms), _fmt_ms(t.tls_ms),
                _fmt_ms(t.ttfb_ms), _fmt_ms(t.total_ms),
            )
        )
        lines.append(f"   [{timing_bar(t)}]")
        if hop.status in (301, 302, 303, 307, 308):
            target = hop.header("Location")
            if target:
                lines.append(f"   redirect → {target}")
        if show_headers:
            for name, value in hop.headers.items():
                lines.append(f"   {name}: {value}")
        lines.append(f"   body: {hop.body_size} bytes")
        lines.append("")

    if result.error:
        lines.append(f"error: {result.error}")
        lines.append("")

    if result.hops:
        lines.append(
            "total: {} over {} hop(s), final status {}".format(
                _fmt_ms(result.total_ms), len(result.hops), result.status
            )
        )
    if show_body and result.body:
        try:
            preview = result.body.decode("utf-8")
        except UnicodeDecodeError:
            preview = "<binary body, not shown>"
        if len(preview) > 2000:
            preview = preview[:2000] + f"\n… ({len(result.body)} bytes total)"
        lines.append("")
        lines.append("body:")
        lines.append(preview)
    return "\n".join(lines).rstrip() + "\n"


def format_json(result: Result) -> str:
    """Machine-readable report: hops, timings, body size, error."""
    payload = result.as_dict()
    if result.body:
        try:
            payload["body_preview"] = result.body[:2000].decode("utf-8")
        except UnicodeDecodeError:
            payload["body_preview"] = None
    return json.dumps(payload, indent=2) + "\n"

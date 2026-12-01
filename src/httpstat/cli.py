"""Command-line interface for httpstat.

Exit codes
----------
0  a response was received (and ``--fail-on`` did not trigger)
1  transport failure (DNS, connect, TLS, timeout, redirect loop) or bad usage
2  the final status matched ``--fail-on``
"""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .client import HttpStatError, fetch
from .report import format_json, format_text

FAIL_ON_CHOICES = ("4xx", "5xx", "error")


def _parse_header(raw: str) -> tuple[str, str]:
    if ":" not in raw:
        raise argparse.ArgumentTypeError(
            f"header must be 'Name: value', got {raw!r}"
        )
    name, value = raw.split(":", 1)
    return name.strip(), value.strip()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="httpstat",
        description=(
            "Inspect an HTTP(S) URL and break down the request into timed "
            "phases: DNS, TCP connect, TLS handshake, time to first byte, "
            "and body transfer. Follows redirects and reports the whole chain."
        ),
    )
    parser.add_argument("url", help="URL to fetch, e.g. https://example.com")
    parser.add_argument(
        "-X", "--method", default="GET",
        help="HTTP method (default: GET)",
    )
    parser.add_argument(
        "--head", action="store_true",
        help="shorthand for --method HEAD",
    )
    parser.add_argument(
        "-H", "--header", action="append", default=[],
        metavar="Name: value",
        help="extra request header (repeatable)",
    )
    parser.add_argument(
        "-d", "--data", default=None,
        help="request body to send (implies Content-Length)",
    )
    parser.add_argument(
        "--timeout", type=float, default=10.0,
        help="per-phase socket timeout in seconds (default: 10)",
    )
    parser.add_argument(
        "--max-redirects", type=int, default=5,
        help="maximum redirects to follow (default: 5)",
    )
    parser.add_argument(
        "--no-verify", action="store_true",
        help="skip TLS certificate verification (insecure)",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="print a machine-readable JSON report instead of text",
    )
    parser.add_argument(
        "--show-headers", action="store_true",
        help="include response headers in the text report",
    )
    parser.add_argument(
        "--show-body", action="store_true",
        help="include a (truncated) body preview in the text report",
    )
    parser.add_argument(
        "--save-body", default=None, metavar="PATH",
        help="write the final response body to PATH",
    )
    parser.add_argument(
        "--fail-on", choices=FAIL_ON_CHOICES, default=None,
        metavar="{4xx,5xx,error}",
        help="exit 2 when the final status matches (error = 4xx or 5xx)",
    )
    parser.add_argument(
        "--user-agent", default=None,
        help="override the User-Agent header (default: httpstat/1.0)",
    )
    parser.add_argument(
        "--version", action="version", version=f"httpstat {__version__}",
    )
    return parser


def _status_matches(status: int | None, fail_on: str) -> bool:
    if status is None:
        return False
    if fail_on == "4xx":
        return 400 <= status < 500
    if fail_on == "5xx":
        return 500 <= status < 600
    return status >= 400  # "error"


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        headers = dict(_parse_header(raw) for raw in args.header)
    except argparse.ArgumentTypeError as exc:
        print(f"httpstat: {exc}", file=sys.stderr)
        return 1
    if args.user_agent:
        headers["User-Agent"] = args.user_agent

    try:
        result = fetch(
            args.url,
            method="HEAD" if args.head else args.method,
            headers=headers,
            data=args.data.encode("utf-8") if args.data is not None else None,
            timeout=args.timeout,
            max_redirects=args.max_redirects,
            verify=not args.no_verify,
        )
    except HttpStatError as exc:
        print(f"httpstat: {exc.kind}: {exc}", file=sys.stderr)
        return 1

    if args.save_body:
        with open(args.save_body, "wb") as fh:
            fh.write(result.body)

    if args.json:
        sys.stdout.write(format_json(result))
    else:
        sys.stdout.write(
            format_text(
                result,
                show_headers=args.show_headers,
                show_body=args.show_body,
            )
        )

    if args.fail_on and _status_matches(result.status, args.fail_on):
        return 2
    return 0


def console_main() -> None:
    raise SystemExit(main())


if __name__ == "__main__":
    console_main()

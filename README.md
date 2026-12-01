# httpstat

A zero-dependency HTTP(S) timing inspector for the command line. Point it at
a URL and it breaks the request down into the phases that actually cost
time — DNS resolution, TCP connect, TLS handshake, time to first byte, and
body transfer — then follows the redirect chain and reports every hop.

```
$ httpstat https://example.com
GET https://example.com

→ 200 OK  https://example.com
   dns  12.4 ms   tcp   8.1 ms   tls  44.6 ms   ttfb  91.2 ms   total  93.0 ms
   [░░░░▒▒▒▓▓▓▓▓▓████████████████████████████▌]
   body: 1256 bytes

total: 93.0 ms over 1 hop(s), final status 200
```

## Why this exists

`curl -w` can print timings, but it hides the redirect chain, gives you no
JSON for CI, and its output is hard to read at a glance. httpstat is the
small tool I reach for when a page is slow and I need to know *which* phase
is slow — DNS, the handshake, or the server thinking — and whether a chain
of redirects is adding round trips.

## Design decisions

- **Raw sockets, not urllib.** Only by owning the socket can the DNS,
  connect, TLS and first-byte phases be timed separately. The HTTP/1.1
  request, header parsing and chunked transfer decoding are all implemented
  in `src/httpstat/client.py`, which is why the package has no runtime
  dependencies.
- **One hop, one timing record.** Each redirect is a fresh connection, so
  each hop carries its own phase breakdown; the total is the sum across
  hops.
- **A status is data, not a failure.** 4xx/5xx responses are reported
  normally and exit 0. `--fail-on` turns them into exit code 2 for CI
  gates, so the default stays friendly for interactive use.
- **303 downgrades POST to GET**, per RFC 9110; 301/302/307/308 preserve
  the method. Redirect loops and `--max-redirects` overruns are transport
  errors (exit 1), not statuses.

## Install

```bash
pip install .
# then
httpstat https://example.com
```

Or run it without installing:

```bash
PYTHONPATH=src python -m httpstat https://example.com
```

Requires Python 3.9+.

## Usage

```bash
httpstat https://example.com                 # text report
httpstat --json https://example.com          # machine-readable report
httpstat --show-headers --show-body URL      # include headers + body preview
httpstat -X POST -d '{"a":1}' -H 'Content-Type: application/json' URL
httpstat --head URL                          # HEAD request
httpstat --max-redirects 0 URL               # refuse to follow redirects
httpstat --no-verify https://self-signed/    # skip TLS verification
httpstat --save-body page.html URL           # save the final body
httpstat --fail-on error URL                 # exit 2 on any 4xx/5xx
```

### Exit codes

| Code | Meaning |
| ---- | ------- |
| 0 | A response was received (and `--fail-on` did not trigger) |
| 1 | Transport failure: DNS, connect, TLS, timeout, redirect loop, bad usage |
| 2 | The final status matched `--fail-on` |

### JSON output

```json
{
  "method": "GET",
  "status": 200,
  "total_ms": 93.0,
  "error": null,
  "hops": [
    {
      "url": "https://example.com",
      "status": 200,
      "reason": "OK",
      "headers": { "...": "..." },
      "timing_ms": {
        "dns_ms": 12.4, "connect_ms": 8.1, "tls_ms": 44.6,
        "ttfb_ms": 91.2, "total_ms": 93.0
      },
      "body_size": 1256
    }
  ],
  "body_size": 1256,
  "body_preview": "<!doctype html>…"
}
```

## Limitations

- **No proxy support.** httpstat connects directly to the target host and
  ignores `HTTP(S)_PROXY`. Behind a corporate proxy, use `curl -w` instead.
  Proxy support (HTTP `CONNECT` tunnelling) is a possible follow-up, but it
  would blur the phase timings — DNS and TCP would then measure the proxy,
  not the target — so it is deliberately out of scope for v1.
- **HTTP/1.1 only.** No HTTP/2 or HTTP/3; the raw-socket design trades
  protocol breadth for exact phase timing.

## Tests

```bash
pip install pytest
pytest
```

The suite (41 tests) runs against local HTTP and TLS servers spun up in
`tests/conftest.py` — no network access needed. The TLS server uses a
self-signed certificate generated with `openssl` at test time.

## Tech stack

- Python 3.9+ standard library only (`socket`, `ssl`, `argparse`)
- pytest for tests

## License

MIT — see [LICENSE](LICENSE).

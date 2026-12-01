"""End-to-end CLI tests: exit codes, output modes, flags."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from httpstat.cli import main

PY = sys.executable
SRC_DIR = Path(__file__).resolve().parent.parent / "src"


def run_cli(*args, **kwargs):
    env = dict(os.environ, PYTHONPATH=str(SRC_DIR))
    return subprocess.run(
        [PY, "-m", "httpstat", *args],
        capture_output=True, text=True, cwd=kwargs.get("cwd", "."),
        env=env, timeout=30,
    )


def test_cli_text_output_exit_zero(base_url, capsys):
    assert main([f"{base_url}/ok"]) == 0
    out = capsys.readouterr().out
    assert "200" in out and "total" in out


def test_cli_json_output_parses(base_url, capsys):
    assert main(["--json", f"{base_url}/ok"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == 200
    assert payload["hops"][0]["timing_ms"]["ttfb_ms"] is not None


def test_cli_fail_on_4xx(base_url):
    assert main(["--fail-on", "4xx", f"{base_url}/notfound"]) == 2
    assert main(["--fail-on", "4xx", f"{base_url}/ok"]) == 0
    assert main(["--fail-on", "5xx", f"{base_url}/notfound"]) == 0


def test_cli_fail_on_5xx_and_error(base_url):
    assert main(["--fail-on", "5xx", f"{base_url}/error"]) == 2
    assert main(["--fail-on", "error", f"{base_url}/error"]) == 2
    assert main(["--fail-on", "error", f"{base_url}/notfound"]) == 2
    assert main(["--fail-on", "error", f"{base_url}/ok"]) == 0


def test_cli_connection_refused_exit_one(capsys):
    assert main(["http://127.0.0.1:1/"]) == 1
    assert "connect" in capsys.readouterr().err


def test_cli_save_body_writes_file(base_url, tmp_path):
    target = tmp_path / "body.txt"
    assert main(["--save-body", str(target), f"{base_url}/ok"]) == 0
    assert target.read_bytes() == b"hello world"


def test_cli_max_redirects_zero_fails(base_url, capsys):
    assert main(["--max-redirects", "0", f"{base_url}/redirect"]) == 1
    assert "redirect" in capsys.readouterr().err


def test_cli_post_with_data_and_header(base_url, capsys):
    assert main([
        "--json", "-X", "POST", "-d", "hi",
        "-H", "X-Token: secret", f"{base_url}/echo",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    echoed = json.loads(payload["body_preview"])
    assert echoed["method"] == "POST"
    assert echoed["body"] == "hi"
    assert echoed["headers"]["X-Token"] == "secret"


def test_cli_head_flag(base_url, capsys):
    assert main(["--head", f"{base_url}/ok"]) == 0
    assert "HEAD" in capsys.readouterr().out


def test_cli_bad_header_format_rejected(capsys):
    assert main(["-H", "NoColonHere", "http://127.0.0.1:1/"]) == 1
    assert "header must be" in capsys.readouterr().err


def test_cli_version_flag(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert "httpstat" in capsys.readouterr().out


def test_cli_subprocess_module_entrypoint(base_url, tmp_path):
    # The real `python -m httpstat` path, as a user would run it.
    proc = run_cli("--json", f"{base_url}/ok", cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["status"] == 200

"""CLI process contract with local Python children only, no kubectl required."""

import json
import sys
import time

import pytest

from scripts import product_inspect as cli


def child(code, timeout=5):
    return cli._bounded_read([sys.executable, "-IBS", "-c", code], timeout=timeout)


def test_capture_only_on_wholly_successful_process(monkeypatch):
    monkeypatch.setattr(cli, "MAX_LOG_BYTES", 64)
    assert child("import sys; sys.stdout.buffer.write(b'x'*64)") == b"x" * 64
    for code in (
        "import sys; sys.stdout.buffer.write(b'x'*65)",
        "import sys; sys.stdout.buffer.write(b'x'*4000000)",
        "import sys; print('usable'); sys.exit(1)",
        "import sys; print('usable'); sys.stderr.write('private')",
        "import sys; sys.stderr.write('private'*100000)",
    ):
        with pytest.raises(OSError, match="incomplete"):
            child(code)
    assert child("import os; assert os.environ['KUBECTL_KUBERC']=='false'") == b""


def test_one_budget_even_after_stdout_has_arrived():
    start = time.monotonic()
    with pytest.raises(OSError, match="incomplete"):
        child("import time; print('usable',flush=True); time.sleep(15)", timeout=0.35)
    assert time.monotonic() - start < 6


def test_kubectl_has_fixed_read_only_scope(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(cli, "_bounded_read", lambda a: seen.append(a))
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    binary = tmp_path / "kubectl"
    config = tmp_path / "dir with spaces" / "diag.config"
    cli.snapshot(binary, config)
    assert seen == [
        [
            str(binary),
            f"--kubeconfig={config}",
            "--context=diag",
            "--cluster=lab",
            "--user=diag-agent",
            "--request-timeout=5s",
            "-n",
            "boutique",
            "logs",
            "-l",
            "app=frontend",
            "-c",
            "server",
            "--prefix=true",
            "--tail=-1",
            "--since=60s",
        ]
    ]


def test_no_ambient_default_config_and_no_serve(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "inspect_once", lambda **kwargs: pytest.fail("unexpected HTTP probe"))
    binary = tmp_path / "kubectl"
    binary.touch()
    config = tmp_path / "diag.config"
    config.touch()
    monkeypatch.setenv("KUBECONFIG", str(config))
    basic = ["--base-url", "http://127.0.0.1:8080", "--expected-cards", "4"]
    explicit = ["--diag-kubeconfig", str(config), "--kubectl", str(binary)]
    for args in (
        basic + explicit,
        basic + explicit + ["--sandbox", "--serve"],
        basic + ["--sandbox", "--kubectl", str(binary)],
        basic + ["--sandbox", "--diag-kubeconfig", str(config), "--kubectl", "kubectl"],
        basic + explicit + ["--sandbox", "--base-url", "http://example.invalid"],
        basic + explicit + ["--sandbox", "--expected-cards", "5"],
    ):
        with pytest.raises(SystemExit) as err:
            cli.main(args)
        assert err.value.code == 2


@pytest.mark.parametrize(("status", "code"), [("violation", 1), ("failed", 2), ("unknown", 3), ("ok", 0)])
def test_exit_remains_the_page_verdict(tmp_path, monkeypatch, capsys, status, code):
    binary = tmp_path / "kubectl"
    binary.touch()
    config = tmp_path / "diag.config"
    config.touch()
    sample = {"probe": {"status": status}, "snapshot": "read_failed", "stage": "unverified", "method": None}
    monkeypatch.setattr(cli, "inspect_once", lambda **kwargs: sample)
    args = [
        "--sandbox",
        "--base-url",
        "http://127.0.0.1:8080",
        "--expected-cards",
        "4",
        "--diag-kubeconfig",
        str(config),
        "--kubectl",
        str(binary),
    ]
    assert cli.main(args) == code
    captured = capsys.readouterr()
    assert not captured.err and json.loads(captured.out) == sample

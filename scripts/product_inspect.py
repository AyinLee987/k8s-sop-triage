"""Inspect one new Boutique sandbox request with an existing read-only diagnostic kubeconfig."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.product_probe import EXIT
from triage.business_probe import DEFAULT_PRODUCT
from triage.product_inspect import MAX_LOG_BYTES, inspect_once
from triage.product_probe import validate_settings


def _bounded_read(argv: list[str], *, timeout: float = 10.0) -> bytes:
    """One process budget across Pods. Never trust a prefix of a failed command or echo stderr."""
    with subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "KUBECTL_KUBERC": "false"},
    ) as proc:
        rejected = threading.Event()

        def reject():
            rejected.set()
            try:
                proc.kill()
            except ProcessLookupError:
                pass

        def guard():
            if proc.stderr.read(1):
                reject()

        alarm = threading.Timer(timeout, reject)
        diagnostics = threading.Thread(target=guard)
        alarm.start()
        diagnostics.start()
        try:
            data = proc.stdout.read(MAX_LOG_BYTES + 1)
            if len(data) > MAX_LOG_BYTES:
                reject()
            code = proc.wait()
            diagnostics.join()
        finally:
            if proc.poll() is None:
                reject()
            alarm.cancel()
            alarm.join()
            diagnostics.join()
        if rejected.is_set() or code:
            raise OSError("incomplete kubectl result")
        return data


def snapshot(binary: Path, config: Path) -> bytes:
    # Allow a short flush after the frontend finishes. One snapshot, no cross-read merging.
    time.sleep(0.35)
    return _bounded_read(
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
    )


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--sandbox", action="store_true", required=True, help="I selected an isolated demo store")
    p.add_argument("--base-url", required=True, help="same sandbox as the diagnostic kubeconfig")
    p.add_argument("--expected-cards", type=int, required=True)
    p.add_argument("--product-id", default=DEFAULT_PRODUCT)
    p.add_argument("--timeout", type=float, default=5.0, help="HTTP socket timeout in seconds")
    p.add_argument("--diag-kubeconfig", type=Path, required=True, help="trusted local read-only diag config")
    p.add_argument("--kubectl", type=Path, required=True, help="absolute path to a trusted kubectl binary")
    args = p.parse_args(argv)
    if (
        not args.kubectl.is_absolute()
        or args.kubectl.name.lower() not in ("kubectl", "kubectl.exe")
        or not args.kubectl.is_file()
        or not args.diag_kubeconfig.is_file()
    ):
        p.error("provide a trusted absolute kubectl binary and existing diagnostic kubeconfig")
    settings = {
        "base_url": args.base_url,
        "expected_cards": args.expected_cards,
        "sandbox": args.sandbox,
        "product_id": args.product_id,
        "timeout": args.timeout,
    }
    try:
        validate_settings(**settings)
    except ValueError as exc:
        p.error(str(exc))
    result = inspect_once(
        **settings, read_logs=lambda: snapshot(args.kubectl, args.diag_kubeconfig.absolute())
    )
    print(json.dumps(result, sort_keys=True))
    return EXIT[result["probe"]["status"]]


if __name__ == "__main__":
    raise SystemExit(main())

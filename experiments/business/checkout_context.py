"""Compare checkout dependency trace continuity on private offline v0.10.3 copies."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from triage.holmes_io import _same_json

from . import catalog_path, upstream

_METHODS = (
    "GetCart",
    "GetProduct",
    "Convert",
    "GetQuote",
    "Convert",
    "Charge",
    "ShipOrder",
    "EmptyCart",
    "SendOrderConfirmation",
)
_OLD = "pb.NewCurrencyServiceClient(cs.currencySvcConn).Convert(context.TODO(),"
_NEW = "pb.NewCurrencyServiceClient(cs.currencySvcConn).Convert(ctx,"
_PROBES = {"TestOrderContext": ("ORDER_CONTEXT ", ())}


def _prepare(source: Path, root: Path, forward: bool):
    if type(forward) is not bool:
        raise ValueError("invalid experiment arm")
    source = source.resolve()
    if source.name == "src":
        source = source.parent
    for entry in upstream.LOCK:
        if entry.startswith("src/checkoutservice/"):
            upstream._copy(entry, root, source)
    checkout = root / upstream.CHECKOUT
    client = checkout / "main.go"
    if client.read_bytes().count(_OLD.encode()) != 1:
        raise ValueError("unexpected currency client")
    if forward:
        upstream._replace(client, _OLD, _NEW)
    return checkout


def _run(source: Path, forward: bool, name="TestOrderContext"):
    prefix, extra = _PROBES[name]
    allowed = {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "TEMP",
        "TMP",
        "TMPDIR",
        "GOPATH",
        "GOMODCACHE",
        "GOCACHE",
        "GOROOT",
        "CGO_ENABLED",
    }
    env = {k: os.environ[k] for k in allowed if k in os.environ}
    env.update(GOPROXY="off", GOSUMDB="off", GOWORK="off", GOENV="off", GOTOOLCHAIN="local", GOTELEMETRY="off")
    with TemporaryDirectory(prefix="boutique-order-context-") as tmp:
        root = Path(tmp).resolve()
        checkout = _prepare(source, root, forward)
        overlay = Path(__file__).resolve().with_name("overlay")
        mapping = root / "overlay.json"
        files = {str(checkout / f): str(overlay / f) for f in ("checkout_context_test.go", *extra)}
        mapping.write_text(json.dumps({"Replace": files}), encoding="utf8")
        proc = subprocess.run(
            [
                "go",
                "test",
                "-json",
                "-mod=readonly",
                "-buildvcs=false",
                f"-overlay={mapping}",
                "-count=1",
                "-timeout=45s",
                f"-run=^{name}$",
                ".",
            ],
            cwd=checkout,
            env=env,
            check=False,
            stdout=subprocess.PIPE,
            timeout=300,
        )
        return catalog_path._read_result(proc, name, prefix)


def _check(data, forward):
    expected = [
        {"method": name, "parent": forward or name != "Convert", "deadline": forward or name != "Convert"}
        for name in _METHODS
    ]
    if not _same_json(data, {"orders": [expected] * 8, "trace_counts": [1 if forward else 3] * 8}):
        raise ValueError("unexpected order sequence, trace continuity or deadline")
    rows = [item for order in data["orders"] for item in order]
    return {
        "orders": len(data["orders"]),
        "calls": len(rows),
        "currency_calls": sum(r["method"] == "Convert" for r in rows),
        "same_trace": sum(r["parent"] for r in rows),
        "with_deadline": sum(r["deadline"] for r in rows),
        "traces_per_order": data["trace_counts"][0],
        "currency_on_order_trace": sum(r["method"] == "Convert" and r["parent"] for r in rows),
    }


def run(source):
    return {
        "revision": upstream.REVISION,
        "in_memory_dependencies": True,
        "original": _check(_run(source, False), False),
        "forwarded": _check(_run(source, True), True),
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        result = run(args.source)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired):
        cli.exit(2, "Could not verify checkout context. Check locked sources, Go and the offline cache.\n")
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()

"""Test old/new/old gRPC channel behavior under a fixed local dial-time routing change."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from triage.holmes_io import _same_json

from . import cart_route, catalog_path, upstream

_TEST = "TestCartConnectionRoute"
_TRANSITIONS = (
    ("shipping", "shipping"),
    ("payment", "payment"),
    ("payment", "shipping"),
    ("shipping", "payment"),
    ("recommendation", "shipping"),
    ("interceptor", "shipping"),
    ("handler", "shipping"),
)
_PEERS = {
    "shipping": ("shippingservice", 1, 1, 200),
    "payment": ("paymentservice", 0, 0, 500),
    "recommendation": ("recommendationservice", 0, 0, 500),
    "interceptor": ("shippingservice", 1, 0, 500),
    "handler": ("shippingservice", 1, 1, 500),
}


def _require(ok):
    if not ok:
        raise ValueError("invalid channel comparison")


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        return catalog_path._read_result(proc, _TEST, "CART_CONNECTION ")


def measure(panel):
    _require(type(panel) is list and len(panel) == len(_TRANSITIONS))
    cases = []
    first_failure = None
    shared = []
    for rows, (initial, next_peer) in zip(panel, _TRANSITIONS, strict=True):
        _require(type(rows) is list and len(rows) == 4)
        changed = int(initial != next_peer)
        for phase, row in enumerate(rows):
            # Only warmup and the new channel may dispatch a fresh dial.
            use_new = phase == 2
            registered, admitted, entered, http = _PEERS[next_peer if use_new else initial]
            methods = cart_route._METHODS if http == 200 else cart_route._METHODS[:-1]
            expected = {
                "client": ("warm", "old", "new", "old")[phase],
                "configured": changed if phase else 0,
                "receiver": changed if use_new else 0,
                "registered": registered,
                "dials": int(phase in (0, 2)),
                "streams": 1,
                "admitted": admitted,
                "entered": entered,
                "http": http,
                "error": cart_route._ERROR if http == 500 else "",
                "rpcs": [
                    {"method": m, "status": "Unimplemented" if http == 500 and m == "GetQuote" else "OK"}
                    for m in methods
                ],
            }
            _require(_same_json(row, expected))
        after = rows[1:]
        if after[0]["http"] == 500 and after[1]["http"] == 200:
            # Enforce actual frontend evidence equivalence, not only status-code equality.
            client = [{k: r[k] for k in ("http", "error", "rpcs")} for r in after]
            if first_failure is None:
                first_failure = client
            _require(_same_json(client, first_failure))
            shared.append(initial)
        cases.append(
            {
                "initial": initial,
                "next": next_peer,
                "after_switch": [{k: v for k, v in r.items() if k not in ("error", "rpcs")} for r in after],
            }
        )
    _require(shared == ["payment", "recommendation", "interceptor", "handler"])
    return {
        "cases": cases,
        "same_client_after_switch": shared,
        "summary": {
            "sequences": len(cases),
            "requests": sum(map(len, panel)),
            "dial_attempts": sum(r["dials"] for rows in panel for r in rows),
            "streams": sum(r["streams"] for rows in panel for r in rows),
            "old_after_switch": sum(r["receiver"] != r["configured"] for rows in panel for r in rows),
            "shared_failure_recovery": len(shared),
        },
    }


def run(source, repeats=1):
    _require(type(repeats) is int and 1 <= repeats <= 20)
    panel = capture(source)
    result = measure(panel)
    for _ in range(repeats - 1):
        _require(_same_json(capture(source), panel))
    return {"version": 1, "synthetic": True, "revision": upstream.REVISION, "repeats": repeats, **result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a fresh output")
    try:
        data = run(args.source, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(data, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - keep all build diagnostics and synthetic requests local
        parser.exit(2, "Cannot verify the isolated connection comparison.\n")
    print(json.dumps(data["summary"]))


if __name__ == "__main__":
    main()

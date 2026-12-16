"""Check which telemetry boundaries record the same pinned GetQuote call over bufconn."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from triage.holmes_io import _same_json

from . import catalog_path, upstream

_TEST = "TestCartSpan"
_ARMS = ("plain", "outer", "inner", "stats", "unsampled", "detached")
_TRIALS = ("payment", "recommendation", "interceptor", "handler", "ok")


def _require(ok):
    if not ok:
        raise ValueError("unexpected GetQuote telemetry")


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        return catalog_path._read_result(proc, _TEST, "CART_SPAN ")


def _expected(arm, trial):
    accepted = trial in ("interceptor", "handler", "ok")
    entered = trial in ("handler", "ok")
    service = {"payment": "Payment", "recommendation": "Recommendation"}.get(trial, "Shipping")
    started = arm == "stats" or (accepted and arm in ("outer", "detached")) or (entered and arm == "inner")
    ended = started and accepted
    code = 0 if trial == "ok" else 12
    otel = "Error" if code else "Unset"
    return {
        "Arm": arm,
        "Registry": "hipstershop." + service + "Service",
        "Tap": 1,
        "Admitted": int(accepted),
        "Entered": int(entered),
        "Tags": 1,
        "Headers": 1,
        "Begin": int(accepted),
        "End": int(accepted),
        "HTTP": 500 if code else 200,
        "ClientStart": 1,
        "ClientEnd": 1,
        "ClientStatus": code,
        "ClientOTel": otel,
        "ServerStart": int(started),
        "ServerEnd": int(ended),
        "ServerStatus": code if ended else -1,
        "ServerOTel": otel if ended else "",
        "TapLinked": True,
        "StartLinked": started and arm != "detached",
        "ServerLinked": ended and arm != "detached",
        "Exported": int(ended),
    }


def measure(rows):
    _require(type(rows) is list and len(rows) == len(_ARMS) * len(_TRIALS))
    arms = {}
    it = iter(rows)
    for arm in _ARMS:
        panel = {}
        for trial in _TRIALS:
            row = next(it)
            _require(_same_json(row, _expected(arm, trial)))
            panel[trial] = {k: v for k, v in row.items() if k != "Arm"}
        arms[arm] = panel
    counts = {
        k: sum(r[k] for r in rows)
        for k in (
            "TapLinked",
            "Headers",
            "Begin",
            "Entered",
            "ClientEnd",
            "ServerStart",
            "ServerEnd",
            "Exported",
            "ServerLinked",
        )
    }
    counts.update(
        started_not_ended=sum(r["ServerStart"] - r["ServerEnd"] for r in rows),
        exported_not_linked=sum(r["Exported"] - int(r["ServerLinked"]) for r in rows),
        arms=len(arms),
        cases=len(_TRIALS),
    )
    return {"summary": counts, "arms": arms}


def run(source, repeats):
    _require(type(repeats) is int and 1 <= repeats <= 20)
    first = capture(source)
    result = measure(first)
    for _ in range(repeats - 1):
        _require(_same_json(first, capture(source)))
    return {"version": 1, "revision": upstream.REVISION, "synthetic": True, "repeats": repeats, **result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output")
    try:
        data = run(args.source, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(data, allow_nan=False, indent=2) + "\n")
    except Exception:  # noqa: BLE001 - do not forward runtime errors or unverified output
        parser.exit(2, "Cannot reproduce the local GetQuote trace experiment.\n")
    print(json.dumps(data["summary"]))


if __name__ == "__main__":
    main()

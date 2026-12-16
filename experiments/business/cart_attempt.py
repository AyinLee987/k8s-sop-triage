"""Measure logical quote calls and native attempts with two client instrumentation modes."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from triage.holmes_io import _same_json

from . import catalog_path, upstream

_TEST = "TestCartAttempts"
_U = "Unavailable"
_P = "Unimplemented"
_TRIALS = {
    "ok": ["OK"],
    "recover_one": [_U, "OK"],
    "recover_two": [_U, _U, "OK"],
    "exhaust": [_U] * 3,
    "committed": [_U],
    "disabled": [_U],
    "payment": [_P],
    "payment_forced": [_P] * 3,
}


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        return catalog_path._read_result(proc, _TEST, "CART_ATTEMPTS ")


def _check(row, mode, trial, attempts):
    n = len(attempts)
    entered = 0 if trial.startswith("payment") else n
    expected = {
        "Mode": mode,
        "Case": trial,
        "Registry": "shippingservice" if entered else "paymentservice",
        "HTTP": 200 if attempts[-1] == "OK" else 500,
        "Attempts": attempts,
        "Previous": ["absent", "1", "2"][:n],
        "Spans": attempts[-1:] if mode == "unary" else attempts,
        "SpanForArrival": [1] * n if mode == "unary" else list(range(1, n + 1)),
        "Admitted": entered,
        "Entered": entered,
    }
    if not _same_json(row, expected):
        raise ValueError("unexpected client, arrival or service observations")


def _metrics(rows):
    return {
        "requests": len(rows),
        "final_errors": sum(r["HTTP"] == 500 for r in rows),
        "attempts": sum(len(r["Attempts"]) for r in rows),
        "failed_attempts": sum(s != "OK" for r in rows for s in r["Attempts"]),
        "failures_before_success": sum(len(r["Attempts"]) - 1 for r in rows if r["HTTP"] == 200),
        "recovered_requests": sum(len(r["Attempts"]) > 1 and r["HTTP"] == 200 for r in rows),
        "entered": sum(r["Entered"] for r in rows),
        "client_spans": sum(len(r["Spans"]) for r in rows),
        "failed_spans": sum(s != "OK" for r in rows for s in r["Spans"]),
        "arrivals_lost_if_parent_deduplicated": sum(
            len(r["SpanForArrival"]) - len(set(r["SpanForArrival"])) for r in rows
        ),
    }


def measure(rows):
    if type(rows) is not list or len(rows) != 2 * len(_TRIALS):
        raise ValueError("incomplete retry panel")
    data = iter(rows)
    summary = {}
    for mode in ("unary", "stats"):
        sample = []
        for trial, attempts in _TRIALS.items():
            row = next(data)
            _check(row, mode, trial, attempts)
            sample.append(row)
        summary[mode] = _metrics(sample)
    return {"summary": summary, "rows": rows}


def run(source, repeats):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("invalid repeats")
    panel = capture(source)
    report = measure(panel)
    for _ in range(1, repeats):
        if not _same_json(panel, capture(source)):
            raise ValueError("inconsistent telemetry")
    return {"version": 1, "synthetic": True, "revision": upstream.REVISION, "repeats": repeats, **report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output")
    try:
        report = run(args.source, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - raw telemetry and build errors stay local
        parser.exit(2, "Could not verify quote retry observations.\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()

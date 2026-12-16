"""Test the endpoint-only time diagnostic against known POST starts in the paired cart lab."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from triage import remediate, window_exposure
from triage.holmes_io import _same_json, read_response
from triage.log_time import NS

from . import cart_window

MS = window_exposure.MS
EPOCH = 1_767_225_600 * NS


def _stamp(t):
    seconds, nanos = divmod(t, NS)
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%S") + f".{nanos:09d}Z"


def _read(start, records):
    """Two in-memory comparisons, each allowed exactly one access to the same fixed slice."""
    data = "\n".join(json.dumps(r, allow_nan=False) for r in records)
    calls = []

    def read(args, timeout):
        calls.append((args, timeout))
        return SimpleNamespace(ok=True, stdout=data)

    client = SimpleNamespace(_run=read)
    opts = {"min_seconds": 0, "max_seconds": 0}
    base = remediate.observe(client, _stamp(start), **opts)
    observed, view = window_exposure.observe(client, _stamp(start), **opts)
    if (
        len(calls) != 2
        or calls[0] != calls[1]
        or not _same_json(base, observed)
        or observed.get("observation_error")
        or (view is None) != (observed["requests"] == 0)
    ):
        raise ValueError("unexpected monitor behavior")
    return {k: base[k] for k in cart_window.METRICS}, view


def _restore(http):
    """Restore relative timestamps on a synthetic epoch. Do not supply request starts."""
    start = EPOCH + cart_window.CUTOFF_MS * MS
    visible = []
    for name, code in (("get", 500), ("post", 302)):
        end = EPOCH + http[name + "_end_ns"]
        if end >= start:
            visible.append(
                {
                    "message": "request complete",
                    "http.req.method": name.upper(),
                    "http.req.id": name,
                    "http.req.path": "/cart",
                    "session": "synthetic-" + name,
                    "timestamp": _stamp(end),
                    "http.resp.status": code,
                    "http.resp.took_ms": http[name + "_ms"],
                }
            )
    return _read(start, visible)


def evaluate(capture, *, actual=None):
    """Warmups are checked separately. An out-of-window POST cannot be evidence for the diagnostic."""
    cart_window.analyze(capture)
    cases = []
    pairs = [capture["warmup"], *capture["pairs"]]
    if actual is not None and len(actual) != 2 * len(pairs):
        raise ValueError("missing window check")
    for index, pair in enumerate(pairs):
        for j, item in enumerate(pair):
            http = item["http"]
            metrics, restored = _restore(http)
            if not _same_json(metrics, http["window"]):
                raise ValueError("inconsistent completion sample")
            if actual is not None and not _same_json([metrics, restored], list(actual[index * 2 + j])):
                raise ValueError("reconstructed timing check disagrees with original records")
            if not index:
                continue
            alone = metrics["http_500"] == 0 and metrics["requests"] == 1
            row = {"arm": item["arm"], "post_only": alone}
            if alone:
                # The start event is known to the evaluator and hidden from the monitor.
                row["post_slow"] = http["post_ms"] >= 180
                row["observed_after_cutoff_ns"] = http["post_end_ns"] - cart_window.CUTOFF_MS * MS
                for k in ("nominal", "sensitivity"):
                    profile = restored[k]
                    if profile["requests"]["inside"]:
                        raise ValueError("crossing incorrectly classified as in-window")
                    row[k] = {
                        "crossing": profile["requests"]["crossing"],
                        "slow_needs_before": profile["slow_non_error_needs_before"],
                        "sum_before_min_ms": profile["sum_before_min_ms"],
                    }
            cases.append(row)
    eligible = [r for r in cases if r["post_only"]]
    summary = {
        "scheduled": len(cases),
        "post_only": len(eligible),
        "slow_posts": sum(r["post_slow"] for r in eligible),
    }
    for k in ("nominal", "sensitivity"):
        summary[k] = {
            "crossing": sum(r[k]["crossing"] for r in eligible),
            "slow_needs_before": sum(r[k]["slow_needs_before"] for r in eligible),
        }
    return {"summary": summary, "windows": cases}


def run(source, pairs):
    actual = []

    def check(start, records):
        actual.append(_read(start, records))

    data = cart_window.capture(source, pairs, on_window=check)
    return {"version": 1, "mode": "loopback", "capture": data, "check": evaluate(data, actual=actual)}


def replay(path):
    data = read_response(path)
    if data.get("mode") == "loopback":
        result = {
            "version": 1,
            "mode": "loopback",
            "capture": data.get("capture"),
            "check": evaluate(data.get("capture")),
        }
        if not _same_json(data, result):
            raise ValueError("invalid prior experiment")
        return {"version": 1, "mode": "reconstructed", "check": result["check"]}
    if not _same_json(data, cart_window.report(data.get("capture"))):
        raise ValueError("invalid prior capture")
    return {"version": 1, "mode": "reconstructed", "check": evaluate(data["capture"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--source", type=Path)
    inputs.add_argument("--replay", type=Path)
    parser.add_argument("--pairs", type=int)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink() or args.replay and args.pairs is not None:
        parser.error("use a new output and specify a pair count only with --source")
    try:
        result = (
            replay(args.replay) if args.replay else run(args.source, 6 if args.pairs is None else args.pairs)
        )
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - never release service logs or identifiers
        parser.exit(2, "Cannot verify local completion-window evidence.\n")
    print(json.dumps(result["check"]["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

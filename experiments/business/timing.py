"""Delay the same mocked Charge at different boundaries, then replay progressively richer telemetry.

Only the verified, local checkout lab is supported. No external services or model calls.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from triage.business_probe import run_once
from triage.holmes_io import parse_object

from .lab import _evidence, _verify
from .runtime import build, services
from .upstream import REVISION, prepare

# Every observation uses one clock. Correlation between clocks is by RPC ID, never wall time.
CLIENT = ("total_us", "before_us", "rpc_us", "after_us")
SERVER = ("total_us", "before_us", "handler_us", "after_us")
ARMS = {
    "T00": "normal",
    "T01": "client_before",
    "T02": "server_before",
    "T03": "handler",
    "T04": "client_after",
}
EXTENDED = {**ARMS, "T05": "server_after", "T06": "rpc_residual"}
# Integer microseconds. Health and added-delay regions are separated by a deliberately wide dead zone.
FAST, SLOW = 80_000, 180_000


def _read(stream, keys):
    lines = stream.readlines()
    if len(lines) != 1 or not lines[0].endswith(b"\n"):
        raise ValueError("expected exactly one complete measurement")
    record = parse_object(lines[0])
    rpc_id = record.pop("id", None)
    if not isinstance(rpc_id, str) or not re.fullmatch("[0-9a-f]{32}", rpc_id):
        raise ValueError("invalid RPC identifier")
    _check_interval(record, keys)
    return rpc_id, record


def _check_interval(record, keys):
    if type(record) is not dict or set(record) != set(keys):
        raise ValueError("unexpected fields in RPC measurement")
    if any(type(v) is not int or not 0 <= v <= 60_000_000 for v in record.values()):
        raise ValueError("invalid duration")
    gap = record["total_us"] - sum(record[k] for k in keys[1:])
    if gap != 0:
        raise ValueError("local segments do not add up")


def join(client_stream, server_stream, seen):
    key, client = _read(client_stream, CLIENT)
    other, server = _read(server_stream, SERVER)
    if key != other or key in seen:
        raise ValueError("unpaired or repeated RPC")
    if server["total_us"] > client["rpc_us"]:
        raise ValueError("incompatible server interval")
    seen.add(key)
    return {"client": client, "server": server}


def intervals(sample):
    """Disjoint intervals within an already paired and checked Charge."""
    return {
        "client_before": sample["client"]["before_us"],
        "client_after": sample["client"]["after_us"],
        "server_before": sample["server"]["before_us"],
        "handler": sample["server"]["handler_us"],
        "server_after": sample["server"]["after_us"],
        "rpc_residual": sample["client"]["rpc_us"] - sample["server"]["total_us"],
    }


def classify(sample):
    """One long interval, or no delay. Do not turn an unobserved residual into a network diagnosis."""
    spans = intervals(sample)
    total = sample["client"]["total_us"]
    if total <= FAST:
        return "normal"
    long = [name for name, value in spans.items() if value >= SLOW]
    if len(long) != 1 or total - spans[long[0]] > FAST:
        return "uncertain"
    return long[0]


def band(value):
    return "short" if value <= FAST else "long" if value >= SLOW else "uncertain"


def bands(sample):
    """Disclose only measurement bands. Prevent random jitter or record ordering from leaking a case."""
    c, s = sample["client"], sample["server"]
    return {
        "initial": {"client_total": band(c["total_us"]), "handler": band(s["handler_us"])},
        "client": {
            "before_rpc": band(c["before_us"]),
            "rpc": band(c["rpc_us"]),
            "after_rpc": band(c["after_us"]),
        },
        "server": {
            "service_total": band(s["total_us"]),
            "before_handler": band(s["before_us"]),
            "after_handler": band(s["after_us"]),
        },
    }


def exercise(url, root, repeats, *, extended=False, on_measurement=None):
    return _exercise(url, root, repeats, EXTENDED if extended else ARMS, classify, on_measurement)


def _exercise(url, root, repeats, arms, classifier, on_measurement):
    if type(repeats) is not int or repeats < 1:
        raise ValueError("positive repeat count required")
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", url):
        raise ValueError("only the disposable loopback lab may be exercised")
    control, events = root / "probe.control", root / "events.jsonl"
    client, server = root / "client.jsonl", root / "server.jsonl"
    if any(p.exists() or p.is_symlink() for p in (control, client, server)):
        raise ValueError("a fresh measurement directory is required")
    seen = set()

    def observe(arm, *, expired=False):
        files = events, client, server
        positions = [p.stat().st_size if p.exists() else 0 for p in files]
        if arm != "T00":
            with control.open("x", encoding="ascii") as f:
                f.write(f"{arm} {int(time.time()) - (61 if expired else 0)}")
        try:
            probe = run_once(url, sandbox=True)
        finally:
            if arm != "T00":
                control.unlink(missing_ok=True)
        with events.open("rb") as f:
            f.seek(positions[0])
            _verify("B00", probe, _evidence([parse_object(line) for line in f]))
        with client.open("rb") as left, server.open("rb") as right:
            left.seek(positions[1])
            right.seek(positions[2])
            sample = join(left, right, seen)
        target = arms["T00" if expired else arm]
        if classifier(sample) != target or probe.duration_seconds * 1e6 < sample["client"]["total_us"]:
            raise RuntimeError(
                f"timing mismatch for {target} probe={probe.duration_seconds} client={sample['client']} server={sample['server']}"
            )
        if on_measurement is not None:
            on_measurement(sample)
        return sample

    observe("T00")
    rows = {}
    for _ in range(repeats):
        order = list(arms)
        secrets.SystemRandom().shuffle(order)
        for arm in order:
            sample = observe(arm)
            recovery = observe("T00")
            rows[secrets.token_hex(16)] = {"target": arms[arm], "sample": sample, "recovery": recovery}
    for arm in list(arms)[1:]:
        observe(arm, expired=True)
    if len(seen) != 2 * len(rows) + len(arms):
        raise ValueError("a measurement was lost")
    return rows


def validate(rows, *, extended=False):
    """Recheck the private manifest before export or scoring. Never sent to the investigator."""
    _validate(rows, EXTENDED if extended else ARMS, classify)


def _validate(rows, arms, classifier):
    counts = Counter()
    for ticket, item in rows.items():
        if (
            not re.fullmatch("[a-f0-9]{32}", ticket)
            or type(item) is not dict
            or set(item) != {"target", "sample", "recovery"}
        ):
            raise ValueError("invalid private measurement")
        if item["target"] not in arms.values():
            raise ValueError("unknown delay condition")
        for field, expected in (("sample", item["target"]), ("recovery", "normal")):
            sample = item[field]
            if type(sample) is not dict or set(sample) != {"client", "server"}:
                raise ValueError("missing measurement")
            for side, keys in (("client", CLIENT), ("server", SERVER)):
                _check_interval(sample[side], keys)
            if sample["server"]["total_us"] > sample["client"]["rpc_us"] or classifier(sample) != expected:
                raise ValueError("measurements do not support expected condition or recovery")
        counts[item["target"]] += 1
    if set(counts) != set(arms.values()) or len(set(counts.values())) != 1:
        raise ValueError("incomplete or unbalanced measurements")


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def run_summary(rows, extended, trace=None):
    """Bind the private controls and repeat count to this run, including the protocol version."""
    return _summary(rows, EXTENDED if extended else ARMS, trace)


def _summary(rows, arms, trace):
    return {
        "revision": REVISION,
        "tasks": len(rows),
        "transactions": len(rows) * 2 + len(arms),
        "expired": len(arms) - 1,
        "recovered": len(rows),
        "conditions": len(arms),
        "controls_sha256": _digest(rows),
        **({"otel_sha256": _digest(trace)} if trace is not None else {}),
    }


def export(rows, out, *, extended=False, trace=None):
    """Private microsecond readings stay separate from the anonymized, quantized observations."""
    validate(rows, extended=extended)
    return _write(rows, out, bands, run_summary(rows, extended, trace), trace)


def _write(rows, out, observations, summary, trace):
    out.mkdir(parents=True, exist_ok=False)
    private = out / "local"
    private.mkdir(mode=0o700)
    tasks = out / "tasks"
    tasks.mkdir()
    for ticket, row in sorted(rows.items()):
        (tasks / (ticket + ".json")).write_text(
            json.dumps(observations(row["sample"]), indent=2) + "\n", encoding="utf8"
        )
    (private / "measurements.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf8")
    if trace is not None:
        (private / "otel.json").write_text(json.dumps(trace, indent=2) + "\n", encoding="utf8")
    (private / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument("--source", type=Path, help="root of the pinned source")
    origin.add_argument("--fetch", action="store_true", help="fetch pinned public files")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--test-overlay", action="store_true", help="also run the Go checks in the temporary copy"
    )
    parser.add_argument("--extended", action="store_true", help="also inject both late server delays")
    parser.add_argument(
        "--trace", action="store_true", help="also require complete upstream OpenTelemetry parent chains"
    )
    args = parser.parse_args()
    if args.trace and (args.repeats * 2 + 1) * len(EXTENDED if args.extended else ARMS) * 3 > 4096:
        parser.error("repeat count exceeds the capacity of the temporary OTLP sink")
    if args.repeats < 1 or args.out.exists() or args.out.is_symlink():
        parser.error("use a positive repeat count and fresh output directory")
    with TemporaryDirectory(prefix="boutique-timing-") as tmp:
        root = Path(tmp).resolve() / "lab"
        prepare(root, args.source)
        build(root, timed=True)
        if args.test_overlay:
            from .timing_overlay import run_tests

            run_tests(root)
        capture = trace = None
        if args.trace:
            from . import rpc_capture

            rpc_capture.build_sink(root, args.test_overlay)
            capture = rpc_capture.Capture(root)
        with services(
            root, root / "probe.control", root / "events.jsonl", timed=True, traced=args.trace
        ) as url:
            rows = exercise(
                url,
                root,
                args.repeats,
                extended=args.extended,
                on_measurement=capture.observe if capture else None,
            )
        if capture:
            trace = capture.finish(rows, run_summary(rows, args.extended)["transactions"])
    summary = export(rows, args.out, extended=args.extended, trace=trace)
    if capture:
        summary["paired_orders"] = trace["paired_orders"]
    print(json.dumps(summary))


if __name__ == "__main__":
    main()

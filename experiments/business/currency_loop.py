"""Measure currency waits on independent, warmed loopback gRPC connections.

The live run needs Node.js 26 and npm. The recorded observations can be
validated and interpreted using only Python. No access to any cluster.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import random
import shutil
import statistics
import subprocess
import tempfile
from collections import Counter
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen

from . import currency_pause, upstream

HERE = Path(__file__).resolve().parent
RUNNER = HERE / "overlay/currency_loop.cjs"
RECORDED = HERE / "currency_loop_sample.jsonl"
_LOCK = {
    "src/currencyservice/server.js": currency_pause.DIGEST,
    "protos/demo.proto": "b1f2fa42c0a9305211bf51fba7d8b5832cd3defd7b8855c327ebd5b1f0f86884",
    "src/currencyservice/package-lock.json": "56ec0c6b88b92b9dc5028e88807eddc38b62b94479f3df7057cc7c03b0f3ad9b",
}
_MODES = ("ok", "relay", "block", "queue")
_PATHS = ("none", "shared", "direct")


def _check(valid):
    if not valid:
        raise ValueError("inconsistent currency loop measurement")


def prepare(folder):
    """Install only dependencies of the two pinned libraries in a fresh folder."""
    _check(not any(folder.iterdir()))
    for source, expected in _LOCK.items():
        with urlopen(upstream.BASE + source, timeout=25) as resp:
            body = resp.read(1_000_000)
        _check(sha256(body).hexdigest() == expected)
        (folder / Path(source).name).write_bytes(body)
    lock = folder / "package-lock.json"
    original = json.loads(lock.read_bytes())["packages"]
    deps = {"@grpc/grpc-js": "1.13.1", "@grpc/proto-loader": "0.7.13"}
    (folder / "package.json").write_text(json.dumps({"private": True, "dependencies": deps}), encoding="utf8")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise RuntimeError("npm is required")
    flags = ["--no-audit", "--no-fund", "--ignore-scripts", "--registry=https://registry.npmjs.org"]

    def install(*args):
        subprocess.run([npm, *args, *flags], cwd=folder, check=True, timeout=120, stdout=subprocess.DEVNULL)

    install("install", "--package-lock-only", "--offline")
    packages = json.loads(lock.read_bytes())["packages"]
    _check(len(packages) == 35)
    for name, pkg in packages.items():
        if name:
            _check(pkg["resolved"].startswith("https://registry.npmjs.org/"))
            _check(all(pkg[k] == original[name][k] for k in ("version", "resolved", "integrity")))
    install("ci")


def schedule():
    rng = random.Random(1098)
    cases = list(itertools.product(_MODES, _PATHS))
    return [case for _ in range(5) for case in rng.sample(cases, len(cases))]


def run(folder, *, order=None):
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node.js 26 is required")
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    proc = subprocess.run(
        [node, str(RUNNER)],
        input=json.dumps(schedule() if order is None else order).encode(),
        cwd=folder,
        env=env,
        stdout=subprocess.PIPE,
        timeout=80,
        check=True,
    )
    return json.loads(proc.stdout)


def _time(x):
    return type(x) in (int, float) and math.isfinite(x) and x >= 0


def verify(record):
    _verify_rows(record, schedule())


def _verify_rows(record, order):
    _check(set(record) == {"node", "rows"} and record["node"].startswith("v26."))
    _check(len(record["rows"]) == len(order))
    for row, (mode, path) in zip(record["rows"], order, strict=True):
        _check(row["mode"] == mode and row["probe"] == path)
        _check(all(_time(row[k]) for k in ("lag", "early")))
        before = row["baseline"]
        _check(_time(before["max"]) and before["max"] <= row["early"])
        _check(all(type(x) is int and x > 0 for x in (before["ticks"], row["samples"], row["ticks"])))
        _check(row["ticks"] > before["ticks"])
        _check((row["check"] is None) == (path == "none"))
        clients = [*row["pair"]] + ([row["check"]] if path != "none" else [])
        keys = ["a", "b"] + ([path] if path != "none" else [])
        _check(
            len(row["pair"]) == 2 and [c["key"] for c in clients] == keys and set(row["seen"]) == set(keys)
        )
        for c in clients:
            seen = row["seen"][c["key"]]
            points = [c["send"], seen["dispatch"], seen["entry"], seen["reply"], c["done"]]
            _check(all(map(_time, points)) and points == sorted(points))
            _check(_time(c["elapsed"]) and abs(c["done"] - c["send"] - c["elapsed"]) < 0.002)
            _check(c["send"] < 30 if c["key"] in ("a", "b") else 80 <= c["send"] <= 140)
        chunks = row["chunks"]
        _check(len(chunks) >= 2)
        _check(all(_time(c["in"]) and _time(c["sent"]) and c["in"] <= c["sent"] for c in chunks))
        # These are relay observations, not one packet per RPC.
        _check(sum(c["in"] < 30 for c in chunks) >= 2)
        if mode == "relay":
            _check(sum(c["sent"] - c["in"] >= 160 for c in chunks) >= 2)


def possible(pair, probe=None, elapsed=None, lag=None):
    """Only predeclared observations, without ground truth or server/relay timestamps."""
    _check(len(pair) == 2 and all(map(_time, pair)))
    _check((probe is None and elapsed is None) or (probe in ("direct", "shared") and _time(elapsed)))
    _check(lag is None or _time(lag))
    if max(pair) < 50:
        candidates = {"ok"}
    elif min(pair) >= 160:
        candidates = {"relay", "block", "queue"}
    else:
        return set(_MODES)
    if elapsed is not None:
        fast = {"ok", "relay"} if probe == "direct" else {"ok"}
        if elapsed < 40:
            candidates &= fast
        elif elapsed >= 60:
            candidates -= fast
    if lag is not None:
        if lag >= 100:
            candidates &= {"block"}
        elif lag < 40:
            candidates -= {"block"}
    return candidates


def results(record, path, sensor=None, extra=False):
    _check(path in _PATHS and sensor in (None, "early", "lag") and not (extra and path == "none"))
    counts = Counter()
    for r in record["rows"]:
        if r["probe"] != path:
            continue
        probe = (path, r["check"]["elapsed"]) if extra else (None, None)
        candidates = possible([x["elapsed"] for x in r["pair"]], *probe, r.get(sensor))
        tag = "healthy" if r["mode"] == "ok" else "slow"
        if not candidates:
            outcome = "conflict"
        elif r["mode"] not in candidates:
            outcome = "wrong" if len(candidates) == 1 else "excluded"
        else:
            outcome = "hit" if len(candidates) == 1 else "ambiguous"
        counts[f"{tag}_{outcome}"] += 1
    return dict(sorted(counts.items()))


def timing_matches(row):
    """Manipulation check only. Never use these timestamps to make a diagnosis."""
    primary = [row["seen"][key] for key in "ab"]
    entry_late = all(v["entry"] >= 160 for v in primary)
    dispatched_early = all(v["dispatch"] < 50 for v in primary)
    dispatched_late = all(v["dispatch"] >= 160 for v in primary)
    held = sum(c["sent"] - c["in"] >= 160 for c in row["chunks"])
    if row["mode"] == "ok":
        return held == 0 and all(v["entry"] < 50 for v in primary)
    if row["mode"] == "queue":
        return held == 0 and dispatched_early and entry_late
    if row["mode"] == "relay":
        return held >= 2 and dispatched_late
    return row["mode"] == "block" and held == 0 and dispatched_late


def summarize(record):
    verify(record)
    rows = record["rows"]
    stats = {}
    for mode in _MODES:
        group = [r for r in rows if r["mode"] == mode]
        stats[mode] = {
            "primary_median_ms": statistics.median(x["elapsed"] for r in group for x in r["pair"]),
            "probe_median_ms": {
                path: statistics.median(r["check"]["elapsed"] for r in group if r["probe"] == path)
                for path in ("direct", "shared")
            },
            "early_detected": sum(r["early"] >= 100 for r in group),
            "reset_detected": sum(r["lag"] >= 100 for r in group),
            "consistent_timings": sum(timing_matches(r) for r in group),
        }
    differences = {"direct": [], "shared": []}
    for offset in range(0, len(rows), 12):
        group = {(r["mode"], r["probe"]): r["pair"] for r in rows[offset : offset + 12]}
        for mode, path in itertools.product(_MODES, differences):
            for with_check, without in zip(group[mode, path], group[mode, "none"], strict=True):
                differences[path].append(abs(with_check["elapsed"] - without["elapsed"]))
    return {
        "node": record["node"],
        "main_calls": sum(len(r["pair"]) for r in rows),
        "extra_calls": sum(r["check"] is not None for r in rows),
        "observations": stats,
        "primary_abs_change_ms": {
            k: {"n": len(v), "median": round(statistics.median(v), 3), "max": round(max(v), 3)}
            for k, v in differences.items()
        },
        "classification": {
            f"{path}/{sensor or 'no_meter'}/{'observed' if extra else 'hidden'}": results(
                record, path, sensor, extra
            )
            for path in _PATHS
            for sensor in (None, "lag", "early")
            for extra in ((False,) if path == "none" else (False, True))
        },
    }


def write_record(record, path):
    with path.open("x", encoding="utf8", newline="\n") as stream:
        for item in [{"node": record["node"]}, *record["rows"]]:
            stream.write(json.dumps(item, allow_nan=False, separators=(",", ":")) + "\n")


def read_record(path=RECORDED):
    head, *rows = (json.loads(s) for s in path.read_bytes().splitlines())
    _check(set(head) == {"node"})
    record = {**head, "rows": rows}
    verify(record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--measure", type=Path, help="Run on loopback and save to a NEW path (downloads locked dependencies)"
    )
    source.add_argument("--read", type=Path, default=RECORDED, help="Read an existing JSONL trial")
    args = parser.parse_args()
    if args.measure:
        if args.measure.exists():
            parser.error("output already exists")
        with tempfile.TemporaryDirectory(prefix="currency-loop-") as temp:
            folder = Path(temp)
            prepare(folder)
            record = run(folder)
        # Keep measurements even if a timing check fails. Do not silently resample.
        write_record(record, args.measure)
    else:
        record = read_record(args.read)
    print(json.dumps(summarize(record), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()

"""Replay a crossed two-caller two-replica loopback bench, or collect a new sample."""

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
from pathlib import Path

from . import currency_loop

HERE = Path(__file__).resolve().parent
RECORDED = HERE / "currency_cross_sample.jsonl"
RUNNER = HERE / "overlay/currency_cross.cjs"
EDGES = ("AX", "AY", "BX", "BY")
METHODS = ("getSupportedCurrencies", "convert")
MODES = (
    "ok",
    "a_up",
    "a_down",
    "x_up",
    "x_down",
    "early",
    "queue",
    "core",
    "pair",
    "both",
    "global",
)
# Only the expected visible intervals. The other five possibilities are unmeasured rivals.
GROUPS = {
    "ok": (),
    "row": ("a_up", "a_down", "client_wait"),
    "column": ("x_up", "x_down", "early", "late", "queue", "core"),
    "edge": ("pair", "edge_wait"),
    "cross": ("both",),
    "all": ("global", "rows", "columns"),
}
SHAPE = {"ok": "ok", **{c: g for g, modes in GROUPS.items() for c in modes}}
AFFECTED = {
    "ok": (),
    "row": ("AX", "AY"),
    "column": ("AX", "BX"),
    "edge": ("AX",),
    "cross": ("AX", "AY", "BX"),
    "all": EDGES,
}
VIEWS = ("none", "target", "intensity", "grid", "outer")
KEYS = ("elapsed", "business", "outer")


def schedule():
    rng = random.Random(2026122826)
    plan = []

    def add(phase, method, mode):
        plan.append(
            {
                "id": f"q{len(plan):03d}",
                "method": method,
                "mode": mode,
                "phase": phase,
                "launch": rng.sample(EDGES, 4),
            }
        )

    for phase, n in (("warm", 2), ("calibration", 5)):
        for _ in range(n):
            for method in METHODS:
                add(phase, method, "ok")
    pairs = list(itertools.product(METHODS, MODES))
    for _ in range(3):
        for method, mode in rng.sample(pairs, len(pairs)):
            add("trial", method, mode)
    return plan


def _check(condition):
    if not condition:
        raise ValueError("inconsistent crossed-probe sample")


def expected(cause, edge):
    hit = edge in AFFECTED[SHAPE[cause]]
    return {
        "elapsed": hit,
        "business": hit and cause == "core",
        "outer": hit and cause in ("core", "queue"),
    }


def bucket(x):
    _check(type(x) in (int, float) and math.isfinite(x) and x >= 0)
    return False if x <= 40 else True if x >= 100 else None


def visible(times, view):
    """Select only the readings in a view, without an injection name or server timestamps."""
    if view == "none":
        return {}
    if view not in VIEWS:
        raise ValueError(view)
    edges = EDGES if view in ("grid", "outer") else ("AX",)
    keys = KEYS if view == "outer" else KEYS[:2]
    return {e: {k: times[e][k] for k in keys} for e in edges}


def compatible(observed, *, fixed_delay=False):
    """Partial observations are wildcards. Never consult the realized fault."""
    kept = set(SHAPE)
    gray = False
    for edge, fields in observed.items():
        _check(edge in EDGES and fields.keys() <= set(KEYS))
        for key, value in fields.items():
            if value is None or bucket(value) is None:
                gray = True
                continue
            slow = bucket(value)
            kept = {c for c in kept if expected(c, edge)[key] == slow}
            if fixed_delay and key == "elapsed" and edge == "AX" and slow:
                kept = {c for c in kept if (c == "both") == (value > 250)}
    return kept, gray


def decide(times, view):
    candidates, gray = compatible(visible(times, view), fixed_delay=view == "intensity")
    shapes = {SHAPE[c] for c in candidates}
    return {
        "candidates": sorted(candidates),
        "gray": gray,
        "shape": next(iter(shapes)) if len(shapes) == 1 and not gray else None,
        "single": next(iter(candidates)) if len(candidates) == 1 and not gray else None,
    }


def stamps(values, n):
    _check(
        len(values) == n
        and all(type(t) in (int, float) and math.isfinite(t) and t >= 0 for t in values)
    )
    _check(sorted(values) == values)
    return values


def readings(row):
    _check(set(row["measurements"]) == set(EDGES))
    result = {}
    for edge, record in row["measurements"].items():
        _check(record["id"] == row["id"] + edge)
        a, b = stamps(record["client"], 2)
        _, o, c, r = stamps(record["server"], 4)
        result[edge] = {
            "elapsed": round(b - a, 3),
            "business": round(r - c, 3),
            "outer": round(r - o, 3),
        }
    return result


def defects(row):
    """Check local lab integrity *after* deciding. No relay or setup timings go to the view."""
    mode = row["mode"]
    seen = row["measurements"]
    errors = []
    sent = [v["client"][0] for v in seen.values()]
    if max(sent) - min(sent) > 20:
        errors.append("skew")
    waiting = []
    for edge, v in seen.items():
        a, b = v["client"]
        d, o, c, r = v["server"]
        _check(a <= d <= o <= c <= r <= b)
        for part, begin, end in (("up", a, d), ("down", r, b)):
            planned = (
                part == "up"
                and (
                    (mode == "pair" and edge == "AX")
                    or (mode == "a_up" and edge[0] == "A")
                    or (mode in ("x_up", "both") and edge[1] == "X")
                    or mode == "global"
                )
            ) or (
                part == "down"
                and (
                    (mode in ("a_down", "both") and edge[0] == "A")
                    or (mode == "x_down" and edge[1] == "X")
                )
            )
            intervals = [stamps(pair, 2) for pair in v[part]]
            if bool(intervals) != planned or any(y - x < 155 for x, y in intervals):
                errors.append(edge + "_" + part)
            if planned and not any(begin <= x <= y <= end for x, y in intervals):
                errors.append(edge + "_" + part + "_missing")
            for before, after in itertools.pairwise(intervals):
                _check(before[0] <= after[0] and before[1] <= after[1])
        if mode in ("early", "queue", "core") and edge[1] == "X":
            first, last = {"early": (d, o), "queue": (o, c), "core": (c, r)}[mode]
            if last - first < 155:
                errors.append(edge + "_process")
            waiting.append((first, last))
    if waiting and max(x for x, _ in waiting) >= min(y for _, y in waiting):
        errors.append("disjoint")
    return errors


def evaluate(archive):
    if archive["failure"] is not None:
        raise ValueError(
            f"collection stopped at {archive['failure']}, partial measurements cannot be scored"
        )
    _check(archive["node"].startswith("v26."))
    trials = []
    for row, assignment in zip(archive["rows"], schedule(), strict=True):
        _check({k: row[k] for k in assignment} == assignment)
        values = readings(row)
        if row["phase"] == "warm":
            continue
        if row["phase"] == "calibration":
            _check(
                all(x["elapsed"] <= 40 for x in values.values()) and not defects(row)
            )
            continue
        choices = {v: decide(values, v) for v in VIEWS}
        trials.append(
            {
                "id": row["id"],
                "method": row["method"],
                "mode": row["mode"],
                "choices": choices,
                "defects": defects(row),
                "values": values,
            }
        )
    return trials


def metrics(rows, view):
    calls = [(r["mode"], r["choices"][view]) for r in rows if not r["defects"]]
    return {
        "valid": len(calls),
        "excluded": len(rows) - len(calls),
        "retained": sum(c in v["candidates"] for c, v in calls),
        "gray": sum(v["gray"] for _, v in calls),
        "empty": sum(not v["candidates"] for _, v in calls),
        "mean": round(statistics.mean(len(v["candidates"]) for _, v in calls), 3)
        if calls
        else None,
        "unique": sum(c == v["single"] for c, v in calls),
        "wrong": sum(v["single"] is not None and c != v["single"] for c, v in calls),
        "correct_shape": sum(SHAPE[c] == v["shape"] for c, v in calls),
        "wrong_shape": sum(
            v["shape"] is not None and SHAPE[c] != v["shape"] for c, v in calls
        ),
    }


def fetch(folder):
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node 26 required")
    _check(subprocess.check_output([node, "--version"]).startswith(b"v26."))
    env = {k: os.environ[k] for k in ("WINDIR", "SYSTEMROOT") if k in os.environ}
    data = subprocess.run(
        [node, str(RUNNER)],
        input=json.dumps(schedule()).encode(),
        cwd=folder,
        env=env,
        timeout=120,
        stdout=subprocess.PIPE,
        check=True,
    )
    return json.loads(data.stdout)


def save(archive, target):
    with target.open("x", encoding="utf-8", newline="\n") as f:
        for value in (
            {"node": archive["node"], "failure": archive["failure"]},
            *archive["rows"],
        ):
            f.write(json.dumps(value, separators=(",", ":"), allow_nan=False) + "\n")


def load(source=RECORDED):
    with source.open(encoding="utf-8") as stream:
        info = json.loads(next(stream))
        return {**info, "rows": [json.loads(line) for line in stream]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--sample", type=Path, default=RECORDED)
    source.add_argument("--collect", type=Path, help="new file for raw measurements")
    opts = parser.parse_args()
    if opts.collect:
        if opts.collect.exists():
            raise FileExistsError(opts.collect)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            currency_loop.prepare(folder)
            archive = fetch(folder)
        save(archive, opts.collect)
    else:
        archive = load(opts.sample)
    trials = evaluate(archive)
    print(
        json.dumps(
            {
                method: {
                    v: metrics([x for x in trials if x["method"] == method], v)
                    for v in VIEWS
                }
                for method in METHODS
            },
            indent=2,
        )
    )
    print("excluded", [(x["id"], x["defects"]) for x in trials if x["defects"]])


if __name__ == "__main__":
    main()

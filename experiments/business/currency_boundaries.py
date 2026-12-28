"""Separate regions of a slow loopback RPC by subtracting nested local durations."""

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
from pathlib import Path

from . import currency_cross as cross
from . import currency_loop

HERE = Path(__file__).resolve().parent
RUNNER = HERE / "overlay/currency_boundaries.cjs"
SAMPLE = HERE / "currency_boundary_sample.jsonl"
EDGES = cross.EDGES
METHODS = cross.METHODS
X = ("AX", "BX")
Y = ("AY", "BY")
TRUTH = {
    "ok": (),
    "near_up": ("near",),
    "near_down": ("near",),
    "up": ("between",),
    "down": ("between",),
    "block": ("far",),
    "late": ("far",),
    "early": ("handler",),
    "core": ("outer",),
    "double": ("between", "far"),
    "long": ("between",),
}
REGIONS = ("near", "between", "far", "handler", "outer")
ORDER = "ANFDO"
VIEWS = ("AO", "ADO", "AFDO", "ANDO", "ANFDO")
# Every subset is admissible, including combinations not in the generator.
SETS = [
    tuple(k for k, b in zip(REGIONS, bits, strict=True) if b)
    for bits in itertools.product([0, 1], repeat=5)
]


def schedule(observe):
    rng = random.Random(2026122834)
    out = []

    def add(phase, method, mode):
        out.append(
            {
                "id": f"b{len(out):03d}",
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
    if observe:
        pairs = list(itertools.product(METHODS, TRUTH))
        for _ in range(3):
            for method, mode in rng.sample(pairs, len(pairs)):
                add("trial", method, mode)
    return out


def durations(record):
    """Only duration differences with both timestamps at one observer."""
    a, b = cross.stamps(record["client"], 2)
    d, o, _, end = cross.stamps(record["server"], 4)
    values = {"A": b - a, "D": end - d, "O": end - o}
    if record["taps"]:
        for k, w in zip("NF", record["taps"], strict=True):
            start, finish = cross.stamps(w["stamps"], 2)
            values[k] = finish - start
    return {k: round(v, 3) for k, v in values.items()}


def compatible(values, view):
    """Evaluate accessible intervals only. Missing, inverted and gray intervals abstain."""
    if view not in VIEWS:
        raise ValueError("unknown view")
    points = [values.get(k) for k in view] + [0]
    indices = [ORDER.index(k) for k in view] + [5]
    if any(
        type(p) not in (float, int) or not math.isfinite(p) or p < 0 for p in points
    ):
        return []
    choices = SETS
    for (a, b), (i, j) in zip(
        itertools.pairwise(points), itertools.pairwise(indices), strict=True
    ):
        delta = round(a - b, 3)
        if delta < -2 or 40 < delta < 100:
            return []
        choices = [
            c
            for c in choices
            if bool(set(c).intersection(REGIONS[i:j])) == (delta >= 100)
        ]
    return choices


def decide(values, view):
    possible = {e: compatible(values[e], view) for e in EDGES}
    if (
        any(possible[e] != [()] for e in Y)
        or not possible["AX"]
        or possible["AX"] != possible["BX"]
    ):
        return []
    return possible["AX"]


def injected(row):
    """After prediction, audit overlap, stream identity and each commanded wait."""
    mode = row["mode"]
    data = row["measurements"]
    errors = []
    start = [d["client"][0] for d in data.values()]
    if max(start) - min(start) > 20:
        errors.append("skew")
    for k in EDGES:
        r = data[k]
        a, b = r["client"]
        d, o, c, end = r["server"]
        if not a <= d <= o <= c <= end <= b:
            errors.append(k + "_order")
        if r["taps"]:
            n, f = r["taps"]
            if (
                any(
                    type(obs["stream"]) is not int
                    or obs["stream"] <= 0
                    or obs["stream"] % 2 == 0
                    for obs in (n, f)
                )
                or n["stream"] != f["stream"]
            ):
                errors.append(k + "_stream")
            n1, n2 = n["stamps"]
            f1, f2 = f["stamps"]
            if not a <= n1 <= f1 <= d <= end <= f2 <= n2 <= b:
                errors.append(k + "_flow")
        hit = mode if k in X else "ok"
        if hit == "block":
            first, last = cross.stamps(r["blocked"], 2)
            if not first <= a <= f1 <= last <= d or last - f1 < 100:
                errors.append(k + "_stall")
        elif r["blocked"]:
            errors.append(k + "_unexpected_block")
        if hit in ("late", "double"):
            released = r["released"]
            if type(released) not in (float, int) or not end + 155 <= released <= f2:
                errors.append(k + "_reply")
        elif r["released"] is not None:
            errors.append(k + "_unexpected_late")
        if (hit == "early" and o - d < 155) or (hit == "core" and end - c < 155):
            errors.append(k + "_inside")
        for region, direction, wait in (
            ("local", "up", 160 if hit == "near_up" else None),
            ("local", "down", 160 if hit == "near_down" else None),
            (
                "middle",
                "up",
                320 if hit == "long" else 160 if hit in ("up", "double") else None,
            ),
            ("middle", "down", 160 if hit == "down" else None),
        ):
            pairs = [cross.stamps(pair, 2) for pair in r[region][direction]]
            if wait is None:
                if pairs:
                    errors.append(k + "_extra")
                continue
            lo, hi = {
                ("local", "up"): (a, n1),
                ("local", "down"): (n2, b),
                ("middle", "up"): (n1, f1),
                ("middle", "down"): (f2, n2),
            }[region, direction]
            # END_STREAM may use an empty final DATA frame in a subsequent chunk.
            if not any(
                lo - 2 <= p <= q <= hi + 2 and q - p >= wait - 5 for p, q in pairs
            ) or any(q - p < wait - 5 for p, q in pairs):
                errors.append(k + "_" + region + "_" + direction)
    return errors


def evaluate(record):
    trials = []
    health = {}
    for observe in (False, True):
        archive = record["observed" if observe else "control"]
        if archive["failure"] is not None:
            raise ValueError(f"incomplete archive {archive['failure']}")
        cross._check(
            archive["node"].startswith("v26.") and archive["observe"] is observe
        )
        calibration = []
        for index, (row, assignment) in enumerate(
            zip(archive["rows"], schedule(observe), strict=True)
        ):
            cross._check({k: row[k] for k in assignment} == assignment)
            defects = []
            values = {}
            try:
                data = row["measurements"]
                cross._check(type(data) is dict and set(data) == set(EDGES))
                for k, r in data.items():
                    if r["id"] != row["id"] + k or len(r["taps"]) != (
                        2 if observe else 0
                    ):
                        raise ValueError("invalid record")
                    values[k] = durations(r)
                    if observe:
                        flow = r["taps"][0]["stream"]
                        # One RPC per connection per slot. A malformed observation
                        # cannot change the expected id of the next valid stream.
                        if flow != 2 * index + 1:
                            defects.append(k + "_stream_gap")
                decisions = (
                    {view: decide(values, view) for view in VIEWS} if observe else {}
                )
                defects.extend(injected(row))
            except (ValueError, KeyError, TypeError, IndexError):
                defects.append("invalid")
                decisions = {view: [] for view in VIEWS}
            if row["phase"] != "trial":
                cross._check(not defects)
                if row["phase"] == "calibration":
                    calibration.extend(val["A"] for val in values.values())
                continue
            trials.append(
                {
                    "assignment": assignment,
                    "values": values,
                    "defects": defects,
                    "decisions": decisions,
                }
            )
        cross._check(len(calibration) == 40 and max(calibration) <= 40)
        health["observed" if observe else "control"] = {
            "median": round(statistics.median(calibration), 3),
            "max": max(calibration),
        }
    return health, trials


def metrics(trials, view):
    counts = Counter(
        n=len(trials),
        defect=0,
        retained=0,
        ambiguous=0,
        ambiguous_miss=0,
        abstained=0,
        unique=0,
        wrong=0,
    )
    for trial in trials:
        if trial["defects"]:
            counts["defect"] += 1
            continue
        answer = trial["decisions"][view]
        truth = TRUTH[trial["assignment"]["mode"]]
        counts["retained"] += truth in answer
        if not answer:
            counts["abstained"] += 1
        elif len(answer) > 1:
            counts["ambiguous"] += 1
            counts["ambiguous_miss"] += truth not in answer
        elif answer == [truth]:
            counts["unique"] += 1
        else:
            counts["wrong"] += 1
    return dict(counts)


def collect(folder, observe):
    node = shutil.which("node")
    if not node:
        raise ValueError("Node 26 required")
    cross._check(subprocess.check_output([node, "--version"]).startswith(b"v26."))
    env = {k: os.environ[k] for k in ("WINDIR", "SYSTEMROOT") if k in os.environ}
    config = {"observe": observe, "schedule": schedule(observe)}
    data = subprocess.run(
        [node, str(RUNNER)],
        input=json.dumps(config).encode(),
        cwd=folder,
        env=env,
        timeout=120,
        stdout=subprocess.PIPE,
        check=True,
    )
    return json.loads(data.stdout)


def record_to(folder, target):
    with target.open("x", encoding="utf8", newline="\n") as fp:
        for kind in ("control", "observed"):
            archive = collect(folder, kind == "observed")
            header = {k: v for k, v in archive.items() if k != "rows"}
            for obj in (header, *archive["rows"]):
                fp.write(
                    json.dumps({kind: obj}, separators=(",", ":"), allow_nan=False)
                    + "\n"
                )
            fp.flush()
            if archive["failure"] is not None:
                raise ValueError(f"{kind} incomplete near {archive['failure']}")


def load(path=SAMPLE):
    out = {}
    with path.open(encoding="utf8") as fp:
        for line in fp:
            ((k, v),) = json.loads(line).items()
            cross._check(k in ("control", "observed"))
            if "node" in v:
                cross._check(k not in out and "rows" not in v)
                out[k] = {**v, "rows": []}
            else:
                out[k]["rows"].append(v)
    cross._check(set(out) == {"control", "observed"})
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--sample", type=Path, default=SAMPLE)
    group.add_argument("--collect", type=Path)
    parser.add_argument(
        "--fixture", type=Path, help="reuse a locally prepared fixture for collection"
    )
    args = parser.parse_args()
    if args.collect:
        if args.collect.exists():
            raise FileExistsError(args.collect)
        if args.fixture:
            record_to(args.fixture, args.collect)
        else:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)
                currency_loop.prepare(path)
                record_to(path, args.collect)
    elif args.fixture:
        parser.error("--fixture requires --collect")
    health, results = evaluate(load(args.collect or args.sample))
    print(
        json.dumps(
            {"calibration": health, "overall": {v: metrics(results, v) for v in VIEWS}}
        )
    )


if __name__ == "__main__":
    main()

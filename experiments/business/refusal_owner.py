"""Compare two possible payment permit holders using only offline, isolated four-order waves."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from scripts.trajectory_review import write
from triage import holmes_io, refusal_review

from . import refusal as lab
from . import refusal_analysis as previous

# These five baselines all have a slow card rejection and three slow successful orders.
# Evaluation keys never enter the decision function.
EXPECTED = {
    "G011": "other_only",
    "G110": "direct_recovery",
    "G111": "masked_by_parallel_wait",
    "H110": "inconclusive",
    "H111": "inconclusive",
}


def _require(ok):
    if not ok:
        raise ValueError("unexpected holder experiment")


def check(data):
    _require(
        type(data) is dict
        and set(data) == {"version", "revision", "orders", "trials"}
        and type(data["version"]) is int
        and data["version"] == 2
        and data["revision"] == lab.upstream.REVISION
        and type(data["orders"]) is int
        and type(data["trials"]) is list
        and 1 <= len(data["trials"]) <= 25
        and data["orders"] == 4 * (3 + 17 * len(data["trials"]))
    )
    for block in data["trials"]:
        _require(type(block) is dict and set(block) == set(lab.ARMS + lab.OWNER_ARMS))
        for name, rows in block.items():
            lab.validate(name, rows, owners=True)


def controls(block, arm):
    _require(arm in EXPECTED)
    mode, shared, rejected, own = arm
    # Disable only explicitly requested delays. Leave the independent
    # holder untouched for ALL three of the original comparisons.
    return {
        "short_refusal": block[f"{mode}{shared}0{own}"],
        "short_other": block[f"{mode}{shared}{rejected}0"],
        "short_both": block[f"{mode}{shared}00"],
    }


def _panel(rows, comparisons):
    return {
        "rejected": [rows[0]["http_ms"]],
        "successful": [r["http_ms"] for r in rows[1:]],
        "slot_us": [r["slot_us"] for r in rows[1:]],
        **{key: [r["http_ms"] for r in values[1:]] for key, values in comparisons.items()},
    }


def _bands(panel):
    return {key: refusal_review._band(values, 1000 if key == "slot_us" else 1) for key, values in panel.items()}


def compare(data):
    check(data)
    aggregate = {key: defaultdict(list) for key in EXPECTED}
    totals = Counter()
    for block in data["trials"]:
        observations = {}
        for arm, expected in EXPECTED.items():
            rows = block[arm]
            baseline = previous._http(rows)
            comparisons = controls(block, arm)
            panels = _panel(rows, comparisons)
            # The older decision process sees no intervention on a third holder.
            history = previous.investigate(baseline, previous._reader(rows, comparisons))
            _require(history and history[-1]["verdict"] == expected)
            if arm.startswith("H"):
                _require(history[-1]["reason"] == "residual_slow")
                panels["release_background"] = [r["http_ms"] for r in block["H0" + arm[2:]][1:]]
                panels["release_and_other"] = [r["http_ms"] for r in block["H010"][1:]]
            observations[arm] = _bands(panels)
            for key, values in panels.items():
                aggregate[arm][key].extend(values)
            totals["cases"] += 1
            totals["resolved"] += int(expected != "inconclusive")
            totals["unresolved"] += int(expected == "inconclusive")
            totals["extra_reads"] += len(history)
        g, h = observations["G111"], observations["H111"]
        _require(
            all(
                g[k] == h[k] == "long"
                for k in ("rejected", "successful", "slot_us", "short_refusal", "short_other")
            )
        )
        _require(g["short_both"] == "short" and h["short_both"] == "long")
        _require(h["release_background"] == "long" and h["release_and_other"] == "short")
        _require(observations["H110"]["release_background"] == "short")
        totals["matched_until_joint"] += 1
    return {
        "version": 1,
        "orders": data["orders"],
        "blocks": len(data["trials"]),
        "original_policy": dict(totals),
        "medians": {arm: {k: median(v) for k, v in row.items()} for arm, row in aggregate.items()},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("trials", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    result = compare(holmes_io.read_response(args.trials))
    write(args.out, result)
    print(json.dumps(result["original_policy"]))


if __name__ == "__main__":
    main()

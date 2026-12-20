"""Observe why a sequential GetQuote can return Unavailable after just one attempt."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from triage.holmes_io import _same_json

from . import cart_attempt, catalog_path

_TEST = "TestCartAttemptSignals"
_CONDITIONS = (*cart_attempt._TRIALS, "both")
_FACTORS = ("exhaust", "committed", "disabled", "both")


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        return catalog_path._read_result(proc, _TEST, "CART_ATTEMPT_SIGNALS ")


def _require(ok):
    if not ok:
        raise ValueError("inconsistent GetQuote signals")


def validate(rows):
    """Reject partial panels, injection metadata and mismatched per-attempt counts before use."""
    _require(type(rows) is list and len(rows) == 2 * len(_CONDITIONS))
    it = iter(rows)
    for mode in ("unary", "stats"):
        for name in _CONDITIONS:
            entry = next(it)
            _require(type(entry) is dict and entry.keys() == {"Observed", "Signals"})
            outcomes = cart_attempt._TRIALS.get(name, ["Unavailable"])
            cart_attempt._check(entry["Observed"], mode, name, outcomes)
            expected = {
                "PolicyMax": 3,
                "RetriesUnavailable": name != "payment_forced",
                "DisableOption": name in ("disabled", "both"),
                "Responses": [
                    "HT" if code == "OK" or name in ("committed", "both") else "T" for code in outcomes
                ],
            }
            _require(_same_json(entry["Signals"], expected))


def _ambiguous(rows, fields):
    """Only group observable values. The two target flags are never part of the old report."""
    groups = defaultdict(list)
    for item in rows:
        meta = item["Signals"]
        projected = {k: v for k, v in item["Observed"].items() if k != "Case"}
        for k in fields:
            projected[k] = meta[k]
        # Use experimental assignment only as the label, after freezing the observation.
        case = item["Observed"]["Case"]
        truth = (case in ("disabled", "both"), case in ("committed", "both"))
        groups[json.dumps(projected, sort_keys=True)].append(truth)
    return sum(len(values) for values in groups.values() if len(set(values)) > 1)


def measure(rows):
    validate(rows)
    counts = {}
    for mode in ("unary", "stats"):
        group = [r for r in rows if r["Observed"]["Mode"] == mode and r["Observed"]["Case"] in _FACTORS]
        single = [r for r in group if len(r["Observed"]["Attempts"]) == 1]
        counts[mode] = {
            "factorial_attempts": [len(r["Observed"]["Attempts"]) for r in group],
            "single_failures": len(single),
            "ambiguous": {
                "previous_signals": _ambiguous(single, ()),
                "plus_method_config": _ambiguous(single, ("PolicyMax", "RetriesUnavailable")),
                "plus_response_events": _ambiguous(single, ("Responses",)),
                "plus_dial_option": _ambiguous(single, ("DisableOption",)),
                "both_probes": _ambiguous(single, ("Responses", "DisableOption")),
            },
        }
    return counts


def run(source, repeats):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("invalid repeat count")
    baseline = cart_attempt.capture(source)
    cart_attempt.measure(baseline)
    first = None
    for _ in range(repeats):
        rows = capture(source)
        validate(rows)
        legacy = [r["Observed"] for r in rows if r["Observed"]["Case"] != "both"]
        _require(_same_json(legacy, baseline))
        if first is None:
            first = rows
        _require(_same_json(rows, first))
    return {"repeats": repeats, "conditions_each": len(first), "modes": measure(first)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    print(json.dumps(run(args.source, args.repeats), sort_keys=True))

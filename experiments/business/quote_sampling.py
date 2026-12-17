"""Exact coverage of synthetic anomalous GetQuote requests on a page of 38.

Hit means at least one anomalous position is checked. Found counts all
anomalous positions checked. Means give equal weight to each start or phase
within one table only. No production frequency or cross-table prior is used.
Positions and phases start at zero. Strata are half-open intervals.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
from fractions import Fraction
from math import comb, prod
from pathlib import Path
from tempfile import TemporaryDirectory

_N, _K = 38, 8
_FIXED = {
    "first8": tuple(range(_K)),
    "spread8": tuple(i * (_N - 1) // (_K - 1) for i in range(_K)),
}
_EDGES = tuple(i * _N // _K for i in range(_K + 1))
_LAYERS = tuple(range(a, b) for a, b in itertools.pairwise(_EDGES))
_CHOICES = {
    "first8": 1,
    "spread8": 1,
    "uniform8": comb(_N, _K),
    "stratified8": prod(map(len, _LAYERS)),
}


def _counts(bad):
    """Count completely missed samples and total anomaly inclusions over all samples."""
    result = {}
    for arm, indexes in _FIXED.items():
        found = len(bad.intersection(indexes))
        result[arm] = (int(found == 0), found)

    # Each anomalous position belongs to C(N-1, K-1) size-K subsets.
    result["uniform8"] = (comb(_N - len(bad), _K), len(bad) * comb(_N - 1, _K - 1))
    misses, found = 1, 0
    for layer in _LAYERS:
        count = len(bad.intersection(layer))
        # The independent selections in all other layers complete each choice.
        found += count * (_CHOICES["stratified8"] // len(layer))
        misses *= len(layer) - count
    result["stratified8"] = (misses, found)
    return result


def _ratio(n, d):
    value = Fraction(n, d)
    return [value.numerator, value.denominator]


def _summary(counts, choices):
    misses, found = zip(*counts, strict=True)
    for m, f in counts:
        # Every sample with a hit includes between one and eight anomalies.
        if not (0 <= m <= choices and choices - m <= f <= _K * (choices - m)):
            raise ValueError("invalid sample count")
    worst = max(misses)
    total = len(counts) * choices
    return {
        "worst_hit": _ratio(choices - worst, choices),
        "worst_positions": [i for i, m in enumerate(misses) if m == worst],
        "mean_hit": _ratio(total - sum(misses), total),
        "mean_miss": _ratio(sum(misses), total),
        "mean_found": _ratio(sum(found), total),
        "always_missed": misses.count(choices),
        "always_hit": misses.count(0),
        "missed_samples": sum(misses),
    }


def _table(layouts, **key):
    counts = [_counts(frozenset(layout)) for layout in layouts]
    return {
        **key,
        "placements": len(counts),
        "strategies": {
            arm: _summary([row[arm] for row in counts], choices) for arm, choices in _CHOICES.items()
        },
    }


def measure():
    """Enumerate all labeled placements, including overlaps between scenario families."""
    single = _table((i,) for i in range(_N))
    runs = [
        _table((range(i, i + length) for i in range(_N - length + 1)), length=length)
        for length in range(1, _N + 1)
    ]
    periodic = [
        _table((range(phase, _N, period) for phase in range(period)), period=period)
        for period in range(2, _N + 1)
    ]
    totals = {
        "single": single["placements"],
        "runs": sum(row["placements"] for row in runs),
        "periodic": sum(row["placements"] for row in periodic),
    }
    if (
        totals != {"single": 38, "runs": 741, "periodic": 740}
        or single["strategies"] != runs[0]["strategies"]
        or single["strategies"] != periodic[-1]["strategies"]
    ):
        raise ValueError("incomplete sampling controls")
    placements = sum(totals.values())
    return {
        "version": 1,
        "synthetic": True,
        "design": {
            "population": _N,
            "draws": _K,
            "position_base": 0,
            **{arm: list(indexes) for arm, indexes in _FIXED.items()},
            "strata_edges": list(_EDGES),
            "choices": dict(_CHOICES),
        },
        "counts": {
            **totals,
            "tables": 1 + len(runs) + len(periodic),
            "placements": placements,
            "evaluations": placements * len(_CHOICES),
        },
        "single": single,
        "runs": runs,
        "periodic": periodic,
    }


def _publish(out, report):
    # A same-volume hard link publishes the closed file atomically and fails
    # if another writer has already created the destination.
    with TemporaryDirectory(dir=out.parent, prefix=".quote-sampling-") as tmp:
        stage = Path(tmp) / "table.json"
        with stage.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(report, stream, allow_nan=False, separators=(",", ":"))
            stream.write("\n")
        os.link(stage, out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True, help="new JSON file")
    args = parser.parse_args(argv)
    try:
        report = measure()
        _publish(args.out, report)
    except OSError:
        parser.exit(2, "Choose a fresh output path on a writable filesystem supporting hard links.\n")
    print(json.dumps(report["counts"]))


if __name__ == "__main__":
    main()

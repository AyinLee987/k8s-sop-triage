"""Audit how well total elapsed time alone reveals one versus two delayed locations."""

from __future__ import annotations

import argparse
import json
from bisect import bisect_left, bisect_right
from pathlib import Path
from statistics import median

from . import timing_pairs as pairs
from . import timing_pairs_capture as capture
from . import timing_pairs_review as review

CUTOFF_NS = 300_000_000


def compare(single, double):
    """Evaluate one fixed cutoff and the ranking induced by longer = two locations."""
    if not single or not double:
        raise ValueError("both delay groups required")
    ordered = sorted(single)
    pairs_count = len(single) * len(double)
    # Pairwise comparisons are dependent. No independence test or confidence
    # interval based on the product of the group sizes is justified here.
    strict = sum(bisect_left(ordered, v) for v in double)
    ties = sum(bisect_right(ordered, v) for v in double) - strict
    tn = bisect_left(ordered, CUTOFF_NS)
    tp = sum(v >= CUTOFF_NS for v in double)
    return {
        "single": {"n": len(single), "ns": [min(single), median(single), max(single)]},
        "pair": {"n": len(double), "ns": [min(double), median(double), max(double)]},
        "cutoff_ns": CUTOFF_NS,
        "single_correct": tn,
        "pair_correct": tp,
        "balanced_accuracy": (tn / len(single) + tp / len(double)) / 2,
        "ranking": {
            "pairs": pairs_count,
            "higher": strict,
            "equal": ties,
            "auc": (strict + ties / 2) / pairs_count,
        },
    }


def audit(run, protocol):
    result, rows, trace = review._replay(run)
    summary = result["summary"]
    if summary["protocol"] != protocol:
        raise ValueError("unexpected delay protocol")
    metrics = {"client_total": ([], [])}
    if trace is not None:
        metrics["place_client"] = ([], [])
    for key, row in rows.items():
        size = len(pairs.locations(row["target"]))
        if size == 0:
            continue
        metrics["client_total"][size - 1].append(row["sample"]["client"]["total_us"] * 1000)
        if trace is not None:
            metrics["place_client"][size - 1].append(trace["tickets"][key]["sample"]["place_client"])
    return {
        "summary": summary,
        "policy_counts": result["groups"]["all"],
        "timing": {name: compare(*data) for name, data in metrics.items()},
    }


def experiment(original, matched):
    first = audit(original, capture.PROTOCOL)
    second = audit(matched, capture.MATCHED)
    if (
        first["summary"]["tasks"] != second["summary"]["tasks"]
        or first["timing"].keys() != second["timing"].keys()
    ):
        raise ValueError("use the same repeat count and tracing policy")
    return {
        "original": first,
        "matched": second,
        "same_policy_counts": first["policy_counts"] == second["policy_counts"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("matched", type=Path)
    args = parser.parse_args()
    print(json.dumps(experiment(args.original, args.matched), indent=2))

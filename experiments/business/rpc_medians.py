"""Stress-test subtraction of marginal RPC duration medians on local Charge triplets.

The two triples must describe exactly the same three successful, nested attempts,
with exact nonnegative local durations in microseconds. A Prometheus percentile or
a bucket boundary is not such a triple. No part of the residual identifies the
network. This replay never contacts the services or reads an assessment.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from itertools import combinations, permutations
from math import comb
from pathlib import Path

from . import timing, timing_pairs_review

_MAX = 96


def _values(triple):
    if (
        type(triple) not in (list, tuple)
        or len(triple) != 3
        or not all(type(n) is int and 0 <= n <= 60_000_000 for n in triple)
    ):
        raise ValueError("three integer microsecond readings required")
    return sorted(triple)


def estimate(client_us, server_us):
    """Enumerate the possible medians without matching by row position or sorted order."""
    client, server = _values(client_us), _values(server_us)
    valid = set()
    for order in permutations(server):
        differences = sorted(c - s for c, s in zip(client, order))
        if differences[0] >= 0:
            valid.add(differences[1])
    if not valid:
        raise ValueError("no nested assignment")
    bands = {timing.band(m) for m in valid}
    return {
        "difference_of_medians_us": client[1] - server[1],
        "possible_medians_us": sorted(valid),
        "band": next(iter(bands)) if len(bands) == 1 else "uncertain",
    }


def _stats(pairs):
    if not 3 <= len(pairs) <= _MAX:
        raise ValueError("triplet replay size outside limit")
    counts = Counter(
        fast_as_slow=0, slow_as_fast=0, held=0, held_wrong=0, held_correct=0, corrected=0, wrong_after=0
    )
    for sample in combinations(pairs, 3):
        client, server = zip(*sample)
        # Break all order information before the comparison, then restore true
        # pairing only to evaluate the result.
        note = estimate(sorted(client), sorted(server))
        middle = sorted(c - s for c, s in sample)[1]
        if min(c - s for c, s in sample) < 0 or middle not in note["possible_medians_us"]:
            raise ValueError("actual attempt missing from feasible pairings")
        naive = timing.band(note["difference_of_medians_us"])
        truth = timing.band(middle)
        wrong = naive != truth and "uncertain" not in (naive, truth)
        counts["triplets"] += 1
        counts["truth_" + truth] += 1
        counts["naive_" + naive] += 1
        counts["changed_median"] += int(middle != note["difference_of_medians_us"])
        counts["fast_as_slow"] += int((truth, naive) == ("short", "long"))
        counts["slow_as_fast"] += int((truth, naive) == ("long", "short"))
        if note["band"] == "uncertain":
            counts["held"] += 1
            counts["held_wrong"] += int(wrong)
            counts["held_correct"] += int(naive == truth != "uncertain")
        else:
            counts["wrong_after"] += int(note["band"] != truth)
            counts["corrected"] += int(wrong and note["band"] == truth)
    if (
        counts["triplets"] != comb(len(pairs), 3)
        or counts["wrong_after"]
        or counts["fast_as_slow"] + counts["slow_as_fast"] != counts["corrected"] + counts["held_wrong"]
    ):
        raise ValueError("invalid comparison")
    return dict(counts)


def laboratory(run):
    """Revalidate the complete lab manifest, samples, recoveries and any recorded traces."""
    summary, rows, _ = timing_pairs_review._replay(run)
    result = {"protocol": summary["summary"]["protocol"], "orders": len(rows)}
    for field in ("sample", "recovery"):
        pairs = [(r[field]["client"]["rpc_us"], r[field]["server"]["total_us"]) for r in rows.values()]
        result[field] = _stats(pairs)
    return result


def example():
    """Illustrations preserving just two marginal medians from the monitoring notes."""
    return {
        method: estimate((10_000, client, 390_000), (1_000, 2_500, client - 9_000))
        for method, client in (("GetProduct", 199_000), ("ListProducts", 181_000))
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--lab", type=Path, action="append", default=[])
    args = parser.parse_args(argv)
    try:
        result = {"version": 1, "illustrations": example(), "lab": [laboratory(p) for p in args.lab]}
        print(json.dumps(result, sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - keep ticket paths and measurements private
        parser.exit(2, "Could not validate local timing controls.\n")


if __name__ == "__main__":
    main()

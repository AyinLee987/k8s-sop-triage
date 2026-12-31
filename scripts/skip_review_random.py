"""R364. Exact site-level randomization at the same review budget by TCP stratum."""

from collections import Counter
from itertools import combinations


def matched(eligible, selection, directions, keep, review):
    """Compare C to every allocation with its two stratum sizes, retaining all sites."""
    sites = keep.keys()
    if (
        sites != review.keys()
        or not selection <= eligible <= sites
        or not directions <= sites
        or any(type(keep[k]) is not bool or type(review[k]) is not bool for k in sites)
        or any(keep[k] != review[k] for k in sites - eligible)
    ):
        raise ValueError("inconsistent site outcomes or review selection")

    base = sum(keep.values())
    delta = {k: review[k] - keep[k] for k in eligible}
    observed = base + sum(delta[k] for k in selection)
    tcp, other = eligible & directions, eligible - directions
    histogram = Counter()
    for a in combinations(tcp, len(selection & tcp)):
        subtotal = base + sum(delta[k] for k in a)
        for b in combinations(other, len(selection & other)):
            histogram[subtotal + sum(delta[k] for k in b)] += 1

    total = sum(histogram.values())
    weighted = sum(score * n for score, n in histogram.items())
    at_least = sum(n for score, n in histogram.items() if score >= observed)
    return {
        "total": total,
        "at_least": at_least,
        "fraction": at_least / total,
        "observed": observed,
        "mean": weighted / total,
        "better": observed * total > weighted,
        "histogram": {str(score): histogram[score] for score in sorted(histogram)},
    }

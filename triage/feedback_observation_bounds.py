"""Sharp overlap and pass-difference bounds for rematching within identical experiment conditions."""

from collections import defaultdict
from dataclasses import dataclass


@dataclass
class _Block:
    n: int = 0
    left: int = 0
    right: int = 0
    left_pass: int = 0
    right_pass: int = 0

    @property
    def low(self):
        return max(0, self.left + self.right - self.n)

    @property
    def high(self):
        return min(self.left, self.right)


def _minimum(blocks, extra, *, swap):
    """For k overlaps the smallest right-minus-left is max(0,k-right_fail) - min(k,left_pass).

    Pick the overlapping runs independently on each side, then match all other visible runs
    to invisible ones. Each feasible increment of k costs -1, then 0, then +1. Since these
    costs never decrease, taking the cheapest increments globally respects every block's
    order. Only the total overlap is fixed, not the numbers contributed by individual blocks.
    """
    base = negative = nonpositive = 0
    for block in blocks:
        if swap:
            passed, failed = block.right_pass, block.left - block.left_pass
        else:
            passed, failed = block.left_pass, block.right - block.right_pass
        low, high = block.low, block.high
        base += max(0, low - failed) - min(low, passed)
        negative += max(0, min(high, failed, passed) - low)
        nonpositive += max(0, min(high, max(failed, passed)) - low)
    return base - min(extra, negative) + max(0, extra - nonpositive)


def bounds(rows):
    """Keep each run's result attached to its availability, including when swapping right-hand runs."""
    blocks = defaultdict(_Block)
    observed = 0
    for sid, condition, left, right, a, b in rows:
        if any(type(x) is not bool for x in (left, right, a, b)):
            raise ValueError("expected boolean availability and pass indicators")
        block = blocks[sid, condition]
        block.n += 1
        block.left += left
        block.right += right
        block.left_pass += left and a
        block.right_pass += right and b
        observed += left and right
    if not blocks:
        raise ValueError("no pairs")
    lo = sum(block.low for block in blocks.values())
    extra = observed - lo
    return {
        "both_min": lo,
        "both_max": sum(block.high for block in blocks.values()),
        "observed_both": observed,
        "net_min": _minimum(blocks.values(), extra, swap=False) if observed else None,
        "net_max": -_minimum(blocks.values(), extra, swap=True) if observed else None,
    }

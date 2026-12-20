"""Compare two points of a cumulative maximum without inventing a delta maximum."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Peak:
    """One read. Epoch identifies a particular uninterrupted histogram lifetime."""

    series: str
    epoch: str
    count: int
    max_ms: float


@dataclass(frozen=True)
class Change:
    added: bool
    higher: bool


def compare(before: Peak, after: Peak, *, uninterrupted: bool | None = None) -> Change | None:
    """None means missing or inconsistent evidence.

    Growth says at least one interval was recorded between reads. It does not
    timestamp either endpoint of that interval or prove recovery. An unchanged
    maximum does not rule out a tie or identify the new intervals' maximum.
    """
    if uninterrupted is not True:
        return None
    for p in (before, after):
        if not isinstance(p, Peak) or not all(type(k) is str and k.strip() for k in (p.series, p.epoch)):
            return None
        if type(p.count) is not int or p.count <= 0:
            return None
        if type(p.max_ms) not in (int, float) or not 0 <= p.max_ms < math.inf:
            return None
    if before.series != after.series or before.epoch != after.epoch:
        return None
    if before.count > after.count or before.max_ms > after.max_ms:
        return None
    if before.count == after.count and before.max_ms != after.max_ms:
        return None
    return Change(after.count > before.count, after.max_ms > before.max_ms)

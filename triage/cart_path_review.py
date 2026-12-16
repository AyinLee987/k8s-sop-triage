"""A finite, offline evidence planner for the add-to-cart lab. No hidden answer or cluster access."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

# Order only breaks otherwise equal decisions.
SOURCES = ("handled", "admitted", "units", "addresses", "dialed")
BUDGET = 3


@dataclass(frozen=True)
class World:
    case: str
    values: tuple

    def __post_init__(self):
        if (
            type(self.case) is not str
            or not self.case
            or not isinstance(self.values, tuple)
            or (tuple(map(type, self.values)) != (bool, bool, int, int, bool))
            or self.values[2] < 0
            or self.values[3] < 0
        ):
            raise ValueError("invalid control for the cart experiment")

    def read(self, op):
        return self.values[SOURCES.index(op)]


@dataclass(frozen=True)
class Cost:
    worst: int
    total: int
    op: str | None


def _split(worlds, op):
    groups = {}
    for world in worlds:
        groups.setdefault(world.read(op), []).append(world)
    return [tuple(g) for g in groups.values()]


@lru_cache(maxsize=1024)
def _optimum(worlds, sources):
    """Minimize worst-case calls, then their total across the remaining distinct controls."""
    best = None
    for op in sources:
        parts = _split(worlds, op)
        if len(parts) < 2:
            continue
        available = tuple(s for s in sources if s != op)
        costs = [_optimum(part, available) for part in parts]
        candidate = Cost(1 + max(c.worst for c in costs), len(worlds) + sum(c.total for c in costs), op)
        if best is None or (candidate.worst, candidate.total) < (best.worst, best.total):
            best = candidate
    return best or Cost(0, 0, None)


def _choices(sources):
    if (
        not isinstance(sources, (list, tuple))
        or any(s not in SOURCES for s in sources)
        or len(sources) != len(set(sources))
    ):
        raise ValueError("unknown or duplicate source")
    return tuple(op for op in SOURCES if op in sources)


def decide(worlds, available, history):
    """Known precondition: HTTP 500, catalog OK and cart Unavailable for one matching call.

    An unavailable reply consumes a read but does not eliminate a candidate. Zero
    and false are observations only when that source is known complete.
    """
    sources = _choices(available)
    if (
        not isinstance(worlds, (list, tuple))
        or not worlds
        or any(not isinstance(w, World) for w in worlds)
        or len({w.case for w in worlds}) != len(worlds)
        or not isinstance(history, (list, tuple))
        or len(history) > BUDGET
    ):
        raise ValueError("invalid review prefix")
    remaining = tuple(worlds)
    counts = [len(remaining)]
    for step in history:
        if not isinstance(step, (list, tuple)) or len(step) != 2 or step[0] not in sources:
            raise ValueError("unexpected source for this prefix")
        op, value = step
        sources = tuple(s for s in sources if s != op)
        if value is not None:
            remaining = tuple(w for w in remaining if type(w.read(op)) is type(value) and w.read(op) == value)
            if not remaining:
                raise ValueError("conflicting observations or unsupported outcome")
        counts.append(len(remaining))
    cost = _optimum(remaining, sources)
    left = BUDGET - len(history)
    known_units = {w.read("units") for w in remaining}
    return {
        "possible": [w.case for w in remaining],
        "counts": counts,
        "answer": remaining[0].case if len(remaining) == 1 else None,
        "units_in_lab": next(iter(known_units)) if len(known_units) == 1 else None,
        "calls_left": left,
        "worst_to_exhaust_evidence": cost.worst,
        "next": cost.op if left else None,
        "budget_risk": cost.worst > left,
        "exhausted": cost.worst == 0,
    }

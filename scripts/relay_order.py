"""R344. Fixed, label-free allocation of the registration and handoff sessions."""

from itertools import permutations
from random import Random

SEED = 202612344
ORDERS = tuple(permutations("ABC"))


def _check(ok):
    if not ok:
        raise ValueError("invalid relay allocation")


def _unique(values):
    _check(not isinstance(values, (str, bytes)))
    items = list(values)
    _check(all(type(x) is str and x and x == x.strip() for x in items))
    _check(len(set(items)) == len(items))
    return sorted(items)


def _numbered(jobs):
    return {f"{i:03}": job for i, job in enumerate(jobs, 1)}


def first(keys):
    order = _unique(keys)
    _check(order)
    Random(SEED).shuffle(order)
    return _numbered([k, "P"] for k in order)


def last(keys):
    """Random blocks of six papers give balanced orders without repeats."""
    order = _unique(keys)
    size = len(ORDERS)
    _check(order and len(order) % size == 0)
    rng = Random(SEED + 1)
    rng.shuffle(order)
    rounds = ({}, {})
    for start in range(0, len(order), size):
        group = order[start : start + size]
        rounds[0].update(zip(group, ORDERS, strict=True))
        # Reject only fixed points. All derangements are equally likely.
        second = rng.sample(ORDERS, size)
        while any(a == b for a, b in zip(ORDERS, second, strict=True)):
            rng.shuffle(second)
        rounds[1].update(zip(group, second, strict=True))
    jobs = []
    for repeat, assigned in enumerate(rounds, 1):
        rng.shuffle(order)
        jobs.extend([k, f"{arm}{repeat}"] for k in order for arm in assigned[k])
    return _numbered(jobs)


def placebo(initial, pools, names):
    """Sample by paper and list length. A chance overlap is retained."""
    _check(isinstance(initial, dict) and isinstance(pools, dict))
    _check(initial and initial.keys() == pools.keys() and type(names) is list)
    candidates = set(_unique(names))
    _check(candidates)
    result = {}
    for k in _unique(initial):
        _check(type(pools[k]) is list)
        seen = _unique(pools[k])
        _check(candidates.issuperset(seen))
        picks = initial[k]
        if picks is None:
            result[k] = None
            continue
        _check(
            type(picks) is list
            and picks == _unique(picks)
            and candidates.issuperset(picks)
        )
        count = len(picks)
        rng = Random(f"{SEED}/placebo/{k}")
        if count <= len(seen):
            draw = rng.sample(seen, count)
        else:
            draw = seen + rng.sample(
                sorted(candidates.difference(seen)), count - len(seen)
            )
        result[k] = sorted(draw)
    return result

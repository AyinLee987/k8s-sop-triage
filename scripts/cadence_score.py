"""R317. Audit simple latency cues and predict held-out long requests without realignment."""

from __future__ import annotations

from fractions import Fraction
from functools import lru_cache
from random import Random
from statistics import median

from scripts import cadence_inputs as source

need, h = source.need, source.h
INPUT = "c9d0b4b2624b2e48c23be99fd13663afa1edb1bef09344939a60d10f40c8f5f4"
DIGEST = "b370540a0284e9314a5563c6aa08ec197969b631a630e75be4c58d403190a38d"
LOCK = source.timing.DOC.with_name("CADENCE_INPUT.json")
DOC = LOCK.with_name("CADENCE.json")
ORDER = (*source.NEW, source.OLD)
GROUP = {**source.timing.audit.fx.CASES, source.OLD: "network"}
SEED = 202612317
REPEATS = 999


def load_inputs():
    data = h.get(LOCK)
    need(set(data) == set(ORDER) and h.digest(data) == INPUT)
    return data


def sequence(page):
    n = page["n"]
    need(type(n) is int and n >= 0)
    need(set(page["routes"]) <= source.ROUTES and sum(page["routes"].values()) == n)
    for kind in ("slow", "ambient", "completion_slow"):
        col = page[kind]
        need(
            sorted(set(col)) == col and all(type(z) is int and 1 <= z <= n for z in col)
        )
    need(len(page["completion_slow"]) == len(page["slow"]))
    slow, ambient, end = map(
        set, (page["slow"], page["ambient"], page["completion_slow"])
    )
    x = tuple(j in slow for j in range(1, n + 1))
    return {
        "start": x,
        "user": tuple(v for j, v in enumerate(x, 1) if j not in ambient),
        "complete": tuple(j in end for j in range(1, n + 1)),
        "drop_middle": x[: n // 2] + x[n // 2 + 1 :],
    }


def cue(group, values):
    """A tie is a declared abstention. All scene-level labels come from the training fold."""
    keys = [k for k in group if values[k] is not None]

    def members(side, skip=None):
        return [Fraction(values[k]) for k in keys if k != skip and GROUP[k] == side]

    a, b = members("app"), members("network")
    separate = None
    if a and b and len(keys) == len(group):
        separate = bool(max(a) < min(b) or max(b) < min(a))
    guessed = {}
    for k in group:
        train = [members(s, k) for s in ("app", "network")]
        if k not in keys or not all(train):
            guessed[k] = "unavailable"
            continue
        da, db = [abs(values[k] - median(v)) for v in train]
        guessed[k] = "app" if da < db else "network" if db < da else "tie"
    return {
        "disjoint": separate,
        "guesses": guessed,
        "correct": sum(g == GROUP[k] for k, g in guessed.items()),
        "ties": sum(g == "tie" for g in guessed.values()),
    }


@lru_cache(maxsize=64)
def models(n):
    """1-based phase s means s, s+p, ... on both halves of the sequence."""
    split = n // 2
    out = []
    for period in range(5, 33):
        for phase in range(period):
            train = sum(1 << i for i in range(phase, split, period))
            full = sum(1 << i for i in range(phase, n, period))
            out.append((train, train.bit_count(), period, phase + 1, full ^ train))
    return tuple(out)


def fit(mask, n):
    """Compare exact F1 ratios with integers. Earlier entries win equal scores."""
    ones = (mask & ((1 << (n // 2)) - 1)).bit_count()
    best = -1
    den = 1
    for left, m, p, s, right in models(n):
        hit = (left & mask).bit_count()
        if hit * den > best * (m + ones):
            best, den = hit, m + ones
            choice = (p, s, left, right)
    return choice


def compare(mask, n):
    p, s, left, right = fit(mask, n)
    scores = []
    details = []
    for data, pred in (
        (mask & ((1 << (n // 2)) - 1), left),
        (mask >> (n // 2), right >> (n // 2)),
    ):
        actual, total, hit = (
            data.bit_count(),
            pred.bit_count(),
            (data & pred).bit_count(),
        )
        f = Fraction(2 * hit, max(1, total + actual))
        details.append(
            {
                "long": actual,
                "predictions": total,
                "hits": hit,
                "f1": round(float(f), 5),
            }
        )
        scores.append(f)
    return min(scores), {
        "period": p,
        "phase": s,
        "train": details[0],
        "test": details[1],
    }


def bitset(series):
    return sum(1 << i for i, x in enumerate(series) if x)


def exceed(series, observed, seed, block, count):
    rng = Random(seed)
    n = len(series)
    groups = [
        (list(range(i, min(n, i + block))), sum(series[i : i + block]))
        for i in range(0, n, block)
    ]
    result = 0
    for _ in range(count):
        draw = sum(
            1 << i for choices, size in groups for i in rng.sample(choices, size)
        )
        result += compare(draw, n)[0] >= observed
    return result


def evaluate(series, seed, *, main=True):
    n = len(series)
    low = sum(series[: n // 2])
    high = sum(series[n // 2 :])
    result = {"n": n, "long": [low, high]}
    if n < 170 or min(low, high) < 5:
        return {**result, "state": "insufficient"}
    observed, view = compare(bitset(series), n)
    if not main:
        return {**result, **view, "state": "sensitivity"}
    draws = {
        "global": exceed(series, observed, seed, n, REPEATS),
        "blocks": exceed(series, observed, seed + 1, 32, REPEATS),
    }
    passes = observed >= Fraction(4, 5) and max(draws.values()) <= 9
    return {
        **result,
        **view,
        "exceed": draws,
        "state": "recovered" if passes else "not_recovered",
    }


def score(data):
    series = {}
    features = {name: {} for name in ("p50", "p90", "p99", "spread", "long_share")}
    for i, k in enumerate(ORDER):
        item = data[k]
        t = item["ticket"]
        for col in t:
            features[col][k] = t[col]
        features["spread"][k] = t["p90"] - t["p50"]
        page = item["front"]
        features["long_share"][k] = None
        if page is None:
            series[k] = {"start": {"state": "no_page"}}
            continue
        xs = sequence(page)
        if page["n"] >= 170:
            features["long_share"][k] = Fraction(sum(xs["start"]), page["n"])
        series[k] = {
            tag: evaluate(x, SEED + 2 * i, main=tag == "start") for tag, x in xs.items()
        }
    groups = {
        name: {column: cue(keys, v) for column, v in features.items()}
        for name, keys in (("fresh", source.NEW), ("with_earlier", ORDER))
    }
    return {
        "input": INPUT,
        "columns": groups,
        "cycle": series,
        "recovered_both": all(
            series[k]["start"]["state"] == "recovered"
            for k in ORDER
            if GROUP[k] == "app"
        ),
        "match_distributions": any(row["disjoint"] for row in groups["fresh"].values()),
        "draws_per_null": REPEATS,
        "seed": SEED,
    }


def verified():
    ref = h.get(DOC)
    need(h.digest(ref) == DIGEST and ref == score(load_inputs()))
    return ref


if __name__ == "__main__":
    report = verified()
    print(report["columns"]["fresh"], report["recovered_both"])

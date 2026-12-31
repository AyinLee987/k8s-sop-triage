"""R355: can a same-quota reading rank the two larger median differences?"""

from argparse import ArgumentParser
from fractions import Fraction
from pathlib import Path

from scripts import quota_window as q

source, h, need = q.source, q.h, q.need


def bounds(first, last, throttled, period_us):
    """Sampling uncertainty only. The host clock cannot locate actual guest period edges."""
    a, b, c, d = first["start"], first["stop"], last["start"], last["stop"]
    need(all(type(x) is int for x in (a, b, c, d, throttled, period_us)))
    need(0 <= a <= b < c <= d and throttled >= 0 and period_us > 0)
    n = throttled * period_us * 1000
    return Fraction(n, d - a), Fraction(2 * n, c + d - a - b), Fraction(n, c - b)


def top_two(values):
    need(len(values) == 4)
    threshold = sorted(values)[-2]
    ids = [i for i, x in enumerate(values, 1) if x >= threshold]
    return ids if len(ids) == 2 else []


def separated(intervals):
    choice = top_two([x[1] for x in intervals])
    if not choice:
        return False
    return min(x[0] for i, x in enumerate(intervals, 1) if i in choice) > max(
        x[2] for i, x in enumerate(intervals, 1) if i not in choice
    )


def low_signals(low, observation):
    """Take no measurements from the partner or the controls-only segment."""
    need(low["arm"] == "A" and low["stage"] == observation["stage"])
    before, after = observation["readings"][1:]
    quota, period = before["leaf"][:2]
    need((quota, period) == (3000, 100000))
    count, recorded, used, _ = low["test"]["leaf"]
    parent = low["test"]["parent"][0]
    band = bounds(before, after, count, period)
    twice_span = after["start"] + after["stop"] - before["start"] - before["stop"]
    cpu = Fraction(used * 2000 * period, twice_span * quota)
    bg = low["background"]
    scores = {
        "elapsed": band[1],
        "quota": Fraction(1000 * quota, period),
        "throttled": int(min(count, parent) > 0),
        "later": low["stage"],
        "background_rps": Fraction(bg["count"] * source.NS, bg["span_ns"]),
        "operation_median_ms": Fraction(low["client"]["elapsed_ns"][0]) / 10**6,
        "post_p95_ms": Fraction(low["client"]["post_ns"][1]) / 10**6,
        "recorded": Fraction(count, recorded),
        "mean_cpu_to_limit": cpu,
    }
    return scores, band


def audit(folder=None):
    raw = h.get(source.FILE)
    need(h.digest(raw) == q.LOCK)
    if folder is not None:
        need(raw == source.export(folder))
    measured = q.measurements(raw)
    run = source.replay(raw)
    need(run["eligible"] and len(run["pairs"]) == 4)
    bands, signals, pairs, target = [], [], [], []
    for i, pair in enumerate(run["pairs"], 1):
        # R174 stores the contrast in low/high order even in a BA switchback.
        left, right = run["windows"][2 * i - 2 : 2 * i]
        low, high = [run["windows"][s - 1] for s in pair["stages"]]
        need(sorted(pair["stages"]) == [left["stage"], right["stage"]])
        stage = low["stage"]
        need(
            pair["valid"]
            and measured[stage - 1]["m"] == 30
            and measured[high["stage"] - 1]["m"] == 300
        )
        scores, band = low_signals(low, raw[stage - 1])
        bands.append(band)
        signals.append(scores)
        change = pair["elapsed_ns"][0]
        if change >= source.THRESHOLD:
            target.append(i)
        pairs.append(
            {
                "pair": i,
                "order": left["arm"] + right["arm"],
                "low_stage": stage,
                "median_change_ms": change / 10**6,
                "margin_ms": (change - source.THRESHOLD) / 10**6,
                "p95_change_ms": pair["elapsed_ns"][1] / 10**6,
                "leaf_counts": low["test"]["leaf"][:2],
                "parent_counts": low["test"]["parent"][:2],
                "elapsed_bounds": [float(x) for x in band],
                "signals": {k: float(v) for k, v in scores.items()},
            }
        )
    selected = {k: top_two([s[k] for s in signals]) for k in signals[0]}
    stable = separated(bands)
    return {
        "source_sha256": q.LOCK,
        "pairs": pairs,
        "target": target,
        "selected": selected,
        "elapsed_separated": stable,
        "advance": stable and selected["elapsed"] == target,
    }


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path)
    print(h.encode(audit(p.parse_args().source)))

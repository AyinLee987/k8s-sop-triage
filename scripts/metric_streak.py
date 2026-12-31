"""R414. Independent local KPI checks with frozen before-only denominators."""

import math
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime
from fractions import Fraction
from statistics import median

from scripts import telecom_coverage as data

h, need = data.h, data.need
DOC = data.DOC.with_name("METRIC_STREAK.json")
DIGEST = "60ccc2274a6f5c2806a629bb6748533e3100de36a8c145f4ed52ae04a30279bd"
METHODS = ("share", "count", "absent", "union", "up", "absolute")
W = data.WIDTH


def control_cuts(cuts):
    """Predefined 20-minute blocks. Exclude any positive overlap with incident buffers."""
    start = (
        int(datetime.fromisoformat(data.DAY).replace(tzinfo=data.ZONE).timestamp())
        * 1000
    )
    times = [start + (2 * i + 1) * W for i in range(18)]
    return {
        f"u{i:02}": t
        for i, t in enumerate(times, 1)
        if all(abs(t - c) >= 3 * W for c in cuts.values())
    }


def series(rows):
    need(next(rows) == data.COLUMNS.split(","))
    samples = defaultdict(lambda: defaultdict(dict))
    n = dups = bad = 0
    for item, name, code, t, value, who in rows:
        n += 1
        t = int(t)
        z = Fraction(value)
        col = samples[who][item, name, code]
        if t not in col:
            col[t] = z
        elif col[t] == z:
            dups += 1
        elif col[t] is not None:
            bad += 1
            col[t] = None
    output = {}
    for who, v in sorted(samples.items()):
        cols = []
        for key in sorted(v):
            clean = sorted((t, y) for t, y in v[key].items() if y is not None)
            cols.append(([t for t, y in clean], [y for t, y in clean]))
        output[who] = cols
    return output, {"rows": n, "duplicates": dups, "conflicts": bad}


def quantile(sorted_values, index):
    base, part = divmod((len(sorted_values) - 1) * index, 4)
    a = sorted_values[base]
    if not part:
        return a
    return a + (sorted_values[base + 1] - a) * Fraction(part, 4)


def evaluate(ts, ys, cut):
    i, j, k = [bisect_left(ts, t) for t in (cut - W, cut, cut + W)]
    if j - i < 5:
        return None
    before = sorted(ys[i:j])
    cadence = median([ts[r] - ts[r - 1] for r in range(i + 1, j)])
    need(cadence > 0)
    center = quantile(before, 2)
    iqr = quantile(before, 3) - quantile(before, 1)
    run = lo = hi = possible = under = over = 0
    for r in range(j, k):
        if r == j or 2 * (ts[r] - ts[r - 1]) > 3 * cadence:
            run = lo = hi = 0
        run += 1
        lo = lo + 1 if ys[r] < before[0] else 0
        hi = hi + 1 if ys[r] > before[-1] else 0
        possible = max(possible, run)
        over = max(over, hi)
        under = max(under, lo)
    after = ys[j:k]
    up = (max(after) - center) / (iqr or 1) if after else None
    absolute = max(up, (center - min(after)) / (iqr or 1)) if after else None
    return {
        "counts": [j - i, k - j],
        "cadence": cadence,
        "longest": [possible, under, over],
        "constant_scale": not iqr,
        "up": up,
        "absolute": absolute,
    }


def winner(scores):
    valid = {k: v for k, v in scores.items() if v is not None and v > 0}
    if not valid:
        return None, []
    best = max(valid.values())
    leaders = sorted(k for k, v in valid.items() if v == best)
    return (leaders[0], []) if len(leaders) == 1 else (None, leaders)


def describe(cols):
    n = len(cols)
    hits = sum(max(v["longest"][1:]) >= 3 for v in cols.values())
    absent = sum(v["counts"][1] == 0 for v in cols.values())
    gap = sum(v["longest"][0] >= 3 for v in cols.values())
    ranks = {
        "share": Fraction(hits, n) if n else None,
        "count": hits,
        "absent": Fraction(absent, n) if n else None,
        "union": Fraction(hits + absent, n) if n else None,
    }
    for m in ("up", "absolute"):
        ranks[m] = max((v[m] for v in cols.values() if v[m] is not None), default=None)
    small = {
        k: [*v["counts"], v["cadence"], *v["longest"], v["constant_scale"]]
        for k, v in cols.items()
    }
    return {
        "eligible": n,
        "hits": hits,
        "testable": gap,
        "missing": absent,
        "stable": None,
        "columns": small,
        "values": {k: float(v) if v is not None else None for k, v in ranks.items()},
    }, ranks


def page(observations, cut):
    rows, raw = {}, {}
    for name, channels in sorted(observations.items()):
        valid = {
            f"m{i:03}": v
            for i, (ts, ys) in enumerate(channels, 1)
            if (v := evaluate(ts, ys, cut)) is not None
        }
        rows[name], raw[name] = describe(valid)
    picks, ties = {}, {}
    for method in METHODS:
        choices = {k: v[method] for k, v in raw.items()}
        need(all(math.isfinite(x) for x in choices.values() if x is not None))
        picks[method], ties[method] = winner(choices)
    top = picks["share"]
    if top:
        row = rows[top]
        n = row["eligible"]
        # Deleting any one hit has the same effect on the fraction.
        remaining = Fraction(row["hits"] - 1, n - 1) if n > 1 else None
        other = {k: v["share"] for k, v in raw.items()}
        other[top] = remaining
        row["stable"] = winner(other)[0] == top
    return {"picks": picks, "ties": ties, "rows": rows}


def collect():
    material = data.verified()
    cuts = material["cuts"]
    src = data.Source()
    series_by_kind = {k: series(src.rows(k)) for k in ("pod", "service")}
    observations = {
        k: v for channels, _ in series_by_kind.values() for k, v in channels.items()
    }
    need([m["rows"] for _, m in series_by_kind.values()] == material["metric_rows"])
    need(
        all(
            observations.keys() == w["metrics"].keys()
            for w in material["windows"].values()
        )
    )
    all_cuts = {**cuts, **control_cuts(cuts)}
    return {
        "source": data.DIGEST,
        "meta": {k: v for k, (_, v) in series_by_kind.items()},
        "cuts": all_cuts,
        "pages": {k: page(observations, t) for k, t in all_cuts.items()},
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["source"] == data.DIGEST)
    for p in d["pages"].values():
        for r in p["rows"].values():
            v = list(r["columns"].values())
            need(len(v) == r["eligible"] and r["missing"] == sum(x[1] == 0 for x in v))
            need(
                r["hits"] == sum(max(x[4:6]) >= 3 for x in v)
                and r["testable"] == sum(x[3] >= 3 for x in v)
            )
    return d


if __name__ == "__main__":
    import sys

    packet = verified()
    if sys.argv[1:] == ["--rebuild"]:
        need(collect() == packet)
    print(h.digest(packet))

"""R319. Request overtaking from one front-end log, without joining services."""

from __future__ import annotations

from collections import Counter, defaultdict
from fractions import Fraction
from itertools import pairwise
from random import Random

from scripts import jitter_score as trial

h, need = trial.h, trial.need
LOCK = trial.DOC.with_name("OVERTAKE_INPUT.json")
DOC = trial.DOC.with_name("OVERTAKE.json")
INPUT = "c29df606a5c2fb11f8abd15825daa1d957af64bab9028f5ad4b2546f2a884f07"
DIGEST = "3515b6fb81a8d122161972988a94b1b762e0cd36c29ab8001fa1dda3a88067e7"
SEED = 202612319
REPS = 999
MS = 1_000_000
CASES = ("R313-FL08",) + tuple(f"R{r}-{c}" for r in (316, 318) for c in trial.CASES)
NEW_A = ("R318-H02", "R318-H03")
NEW_N = ("R318-H01", "R318-H04")
OLD_N = ("R313-FL08", "R316-H01", "R316-H04")


def validate(batch):
    need(set(batch) == set(CASES))
    old = trial.cadence.load_inputs()
    new = trial.load_inputs()["observations"]
    for k, ob in batch.items():
        era, case = k.split("-")
        view = new[case]["cues"] if era == "R318" else old[case]
        page = view["front"]
        if page is None:
            need(ob is None)
            continue
        need(
            ob is not None
            and all(ob[key] == page[key] for key in ("digest", "step", "stats"))
        )
        rows = ob["rows"]
        need(
            len(rows) + ob["clock_drop"]
            == ob["n_product"]
            == page["routes"].get("product", 0)
        )
        need(type(ob["clock_drop"]) is int and ob["clock_drop"] >= 0)
        need(sorted(q[2] for q in rows) == list(range(len(rows))))
        seen = set()
        for start, end, rank, took, bg, item in rows:
            need(all(type(v) is int and v >= 0 for v in (start, end, rank, took, item)))
            need(
                type(bg) is bool
                and start <= end
                and abs(end - start - took * MS) <= 2 * MS
            )
            need(item <= len(seen))
            seen.add(item)


def load_inputs():
    data = h.get(LOCK)
    need(h.digest(data) == INPUT)
    validate(data)
    return data


def close_pairs(rows):
    """Adjacent after filtering. Exclude unreliable pairs, never sort away a clock jump."""
    rejected = Counter()
    pairs = []
    for i, (a, b) in enumerate(pairwise(rows)):
        gap = b[0] - a[0]
        if gap < 0:
            rejected["backward"] += 1
        elif gap == 0:
            rejected["tie"] += 1
        elif gap >= 100 * MS:
            rejected["far"] += 1
        elif (b[1] - a[1]) * (b[2] - a[2]) < 0:
            rejected["order_conflict"] += 1
        else:
            pairs.append((i, gap, a[1] - b[1] > 10 * MS))
    need(sum(rejected.values()) + len(pairs) == max(0, len(rows) - 1))
    return pairs, dict(rejected)


def summarize(pairs):
    return [sum(v for _, _, v in pairs), len(pairs)]


def cuts(rows):
    pairs, reject = close_pairs(rows)
    greedy = []
    for pair in pairs:
        if not greedy or pair[0] > greedy[-1][0] + 1:
            greedy.append(pair)
    small = [p for p in pairs if p[1] < 50 * MS]
    rest = [p for p in pairs if p[1] >= 50 * MS]
    same = [p for p in pairs if rows[p[0]][5] == rows[p[0] + 1][5]]
    return {
        "n": len(rows),
        "excluded": reject,
        "adjacent": summarize(pairs),
        "unique": summarize(greedy),
        "same": summarize(same),
        "near": summarize(small),
        "far": summarize(rest),
    }


def dispersion(rows):
    if not rows:
        return None
    durations = sorted(r[3] for r in rows)
    n = len(rows)
    return durations[(9 * n - 1) // 10] - durations[(n - 1) // 10]


def shuffle_stat(rows, short):
    """Only shuffle recorded integer durations. Keep eligibility, start gaps and endpoints fixed."""
    rng = Random(SEED)
    groups = defaultdict(list)
    for i, q in enumerate(rows):
        groups[q[0] // (10_000 * MS) if short else 0].append(i)
    ds = [q[3] for q in rows]
    eligible = [idx for idx in groups.values() if len({ds[i] for i in idx}) > 1]
    pairs, _ = close_pairs(rows)
    # Integer durations imply that  (d0-d1)*MS > gap + 10*MS
    # is equivalent to d0-d1 > floor(gap/MS)+10.
    limits = [(i, g // MS + 10) for i, g, _ in pairs]

    def hits(d):
        return sum(d[i] - d[i + 1] > limit for i, limit in limits)

    counts = Counter()
    sampled = ds.copy()
    for _ in range(REPS):
        for idx in eligible:
            vals = [ds[i] for i in idx]
            rng.shuffle(vals)
            for i, v in zip(idx, vals, strict=True):
                sampled[i] = v
        counts[hits(sampled)] += 1
    return {
        "exchangeable": sum(map(len, eligible)),
        "on_logged_ms": hits(ds),
        "histogram": [list(x) for x in sorted(counts.items())],
        "sum": sum(n * f for n, f in counts.items()),
    }


def analyze(ob):
    if ob is None:
        return None
    rows = ob["rows"]
    users = [q for q in rows if not q[4]]
    return {
        "main": cuts(users),
        "all": cuts(rows),
        "spread": dispersion(users),
        "global": shuffle_stat(users, False),
        "short": shuffle_stat(users, True),
    }


def value(row, key):
    if row is None:
        return None
    main = row["main"]
    if key == "spread":
        return row[key]
    if key == "strata":
        strata = [main[q] for q in ("near", "far")]
        if min(n for _, n in strata) < 3:
            return None
        return sum(Fraction(num, n) for num, n in strata) / 2
    if key in ("global", "short") and 2 * row[key]["exchangeable"] <= main["n"]:
        return None
    arm = row["all"] if key == "all" else main
    qty, n = arm["unique" if key == "unique" else "adjacent"]
    if n < 10:
        return None
    x = Fraction(qty, n)
    if key in ("global", "short"):
        x -= Fraction(row[key]["sum"], REPS * n)
    return x


def compare(scenes, key, network=NEW_N):
    xs = [value(scenes[k], key) for k in NEW_A]
    ys = [value(scenes[k], key) for k in network]
    if None in xs + ys:
        return "insufficient"
    if min(xs) > max(ys):
        return "higher"
    if max(xs) < min(ys):
        return "lower"
    return "overlap"


def decide(scenes):
    keys = ("adjacent", "all", "unique", "strata", "short")
    checks = {k: compare(scenes, k) for k in (*keys, "global", "spread")}
    checks["archive"] = compare(scenes, "adjacent", OLD_N)
    return {
        "checks": checks,
        "consider_validation": checks["spread"] == "overlap"
        and all(checks[k] == "higher" for k in (*keys, "archive")),
    }


def score(data):
    scenes = {k: analyze(data[k]) for k in CASES}
    return {"input": INPUT, "scenes": scenes, **decide(scenes)}


def verified():
    data = load_inputs()
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and score(data) == obj)
    return obj


if __name__ == "__main__":
    print(verified()["checks"])

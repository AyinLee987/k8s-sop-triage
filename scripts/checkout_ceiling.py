"""R186. Check which checkout paths a change detector retains.

The two checkout paths share some dependencies. Compare like-for-like window
summaries, without treating interleaved transactions as simultaneous pairs.
The intervention schedule is used to score scope and identify baseline windows.
"""

from __future__ import annotations

from pathlib import Path
from statistics import median

from scripts import checkout_resource_replay as new

second = new.replica
first = second.timing
h = new.h
MS = 1_000_000
N = 12
ROOT = new.FILE.parent
FILES = {"166": second.FILE, "169": new.FILE, "151": first.SOURCE}
AFFECTED = {
    "L": "A",
    "M": "B",
    "D": "A",
    "T": "AB",
    "P": "AB",
    "X": "AB",
    "Q": "AB",
    "-": "",
}
POLICIES = ("180", "250", "either", "median")
MODES = ("own", "relative")


def require(ok):
    if not ok:
        raise ValueError("invalid checkout comparison")


def summarize(timings):
    require(len(timings) == N and all(type(t) is int and t > 0 for t in timings))
    return {
        "180": sum(t >= 180 * MS for t in timings),
        "250": sum(t > 250 * MS for t in timings),
        "median_ns": median(timings),
    }


def measure(window):
    rows = window["payload"][2]
    require(len(rows) == 2 + 2 * N)
    times = {lane: [] for lane in "AB"}
    for index, (i, side, _, _, elapsed, ok) in enumerate(rows):
        require(type(i) is int and i == index and side in times and ok is True)
        if i >= 2:
            times[side].append(elapsed)
    return {lane: summarize(values) for lane, values in times.items()}


def contrast(now, before):
    return {
        s: {key: now[s][key] - before[s][key] for key in ("180", "250", "median_ns")}
        for s in "AB"
    }


def classify(change, mode, min_extra):
    """For n=12, at least 4 percentage points means one net extra slow call."""
    require(mode in MODES and type(min_extra) is int and min_extra in (1, 2))
    result = {k: "" for k in POLICIES}
    for side, peer in (("A", "B"), ("B", "A")):

        def value(k, side=side, peer=peer):
            return change[side][k] - (change[peer][k] if mode == "relative" else 0)

        a, b = value("180") >= min_extra, value("250") >= min_extra
        for key, hit in zip(
            POLICIES, (a, b, a or b, value("median_ns") >= 25 * MS), strict=True
        ):
            if hit:
                result[key] += side
    return result


def source(folder, run):
    require(run in FILES)
    data = first.read(folder / FILES[run].name)
    if run == "151":
        first.replay(data)
        order = first.choice.ORDER
    else:
        if run == "169":
            new.analyze(data)
            data = data["orders"]
        else:
            second.replay(data)
        order = second.choice.ORDER
    windows = data["windows"]
    require(len(windows) == len(order) and order[0] == order[-1] == "-")
    require(
        all(
            (w["delay"] or "-") == code and w["stage"] == i
            for i, (w, code) in enumerate(zip(windows, order, strict=True), 1)
        )
    )
    return order, [measure(w) for w in windows]


def compare(order, levels):
    require(len(order) == len(levels) and order[0] == order[-1] == "-")
    rows = []
    before = 0
    for i, code in enumerate(order[1:], 1):
        changes = contrast(levels[i], levels[before])
        scopes = {
            mode: {str(minimum): classify(changes, mode, minimum) for minimum in (1, 2)}
            for mode in MODES
        }
        # This later control cannot affect alerts.
        after = order.index("-", i + 1) if code != "-" else None
        cross = contrast(levels[i], levels[after]) if after is not None else None
        rows.append(
            {
                "window": i + 1,
                "baseline": before + 1,
                "later": after + 1 if after is not None else None,
                "code": code,
                "target": AFFECTED[code],
                "predicted": scopes,
                "prior": levels[before],
                "now": levels[i],
                "delta": changes,
                "follow_up": cross,
            }
        )
        if code == "-":
            before = i
    return rows


def score(rows, mode, threshold, policy):
    require(
        mode in MODES
        and type(threshold) is int
        and threshold in (1, 2)
        and policy in POLICIES
    )
    hits = extra = exact = both = one = neither = gained = lost = 0
    for r in rows:
        positive = set(r["target"])
        methods = r["predicted"][mode][str(threshold)]
        flagged = set(methods[policy])
        hits += len(flagged & positive)
        extra += len(flagged - positive)
        exact += flagged == positive
        if len(positive) == 2:
            both += len(flagged) == 2
            one += len(flagged) == 1
            neither += not flagged
        previous = positive.symmetric_difference(methods["180"])
        wrong = positive.symmetric_difference(flagged)
        gained += len(previous - wrong)
        lost += len(wrong - previous)
    return {
        "hits": hits,
        "extra": extra,
        "exact": exact,
        "shared": [both, one, neither],
        "fixed": gained,
        "broken": lost,
        "net": gained - lost,
    }


def describe(rows):
    positives = [(r, s) for r in rows for s in r["target"]]
    exposed = len(positives)
    full = [(r, s) for r, s in positives if r["prior"][s]["180"] == N]
    big = [(r, s) for r, s in positives if r["delta"][s]["median_ns"] >= 25 * MS]
    missed = [(r, s) for r, s in big if s not in r["predicted"]["own"]["1"]["180"]]

    def ident(items):
        return [f"{r['window']}{s}" for r, s in items]

    return {
        "windows": len(rows),
        "positive": exposed,
        "negative": len(rows) * 2 - exposed,
        "saturated": ident(full),
        "increased": ident(big),
        "missed": ident(missed),
        "missed_at_ceiling": len(set(ident(full)) & set(ident(missed))),
        "also_vs_later": sum(r["follow_up"][s]["median_ns"] >= 25 * MS for r, s in big),
        "policy": {
            m: {str(t): {k: score(rows, m, t, k) for k in POLICIES} for t in (1, 2)}
            for m in MODES
        },
    }


def analyze(folder=ROOT):
    out = {}
    for run in FILES:
        order, levels = source(Path(folder), run)
        rows = compare(order, levels)
        out[run] = {"rows": rows, "score": describe(rows)}
    return out


if __name__ == "__main__":
    print(h.encode({k: v["score"] for k, v in analyze().items()}))

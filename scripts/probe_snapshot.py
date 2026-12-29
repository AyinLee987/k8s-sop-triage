"""R212. What the end counters can establish when the start histogram is missing."""

import hashlib
from collections import Counter

from scripts import checkout_clock_trial as source
from scripts import harness_session as h

require = source.require
SIDES = source.study.SIDES
DOC = source.SOURCE.with_name("PROBE_SNAPSHOT.json")
SHA = "7119f7d70b5e0303a3a25a264709ffd6c9e0f9c45597d54554a98307feb0a74f"


def feasible(prior_n, prior_le, n, end_n, end_le):
    """All count-level completions. Prior and current windows do not overlap."""
    require(
        all(type(i) is int and i >= 0 for i in (prior_n, prior_le, n, end_n, end_le))
    )
    require(prior_le <= prior_n and end_le <= end_n and n >= 4 and prior_n >= 4)
    remaining_fast = end_le - prior_le
    remaining_slow = end_n - end_le - (prior_n - prior_le)
    cases = [k for k in range(n + 1) if n - k <= remaining_fast and k <= remaining_slow]
    require(cases)
    return cases


def pick(business, side, counts):
    require(side in "AB" and len(side) == 1)
    require(business in ("slow", "fast", "undetermined"))
    if business != "slow":
        return None
    relevant = side + source.choice.SHARED
    slow = [k for k in relevant if counts[k] == "slow"]
    if len(slow) == 1 and all(k == slow[0] or counts[k] == "fast" for k in relevant):
        return slow[0]
    return None


def projection(data):
    """Return only validated count observations. Never include intervention or rule output."""
    rows, _, res = source.replay(data)
    require(res["passed"])
    out = []
    for old, active, current in zip(
        rows[:-1], rows[1:], data["windows"][1:], strict=True
    ):

        def counts(row, k):
            p = row[k]["probes"]["D"] if k in ("A", "B") else row["A"]["probes"][k]
            return p["count"], p["le"]

        visible = {}
        start = {}
        for k in SIDES:
            prior_n, prior_le = counts(old, k)
            n, f = counts(active, k)
            b = current["after"]["values"][k]
            entry = [prior_n, prior_le, n, b["count"], b["le"]]
            require(n - f in feasible(*entry))
            visible[k] = entry
            a = current["before"]["values"][k]
            start[k] = [a["count"], a["le"]]
            require([a["count"] + n, a["le"] + f] == entry[-2:])
        business = {
            lane: [active[lane][z] for z in ("lower", "upper")] for lane in "AB"
        }
        out.append((business, visible, start))
    return out


def archive():
    require(hashlib.sha256(source.SOURCE.read_bytes()).hexdigest() == SHA)
    return projection(source.read(source.SOURCE))


def inspect(business, visible, start):
    states = {mode: {} for mode in ("prior", "end", "sure", "actual")}
    spans = {}
    for k in SIDES:
        pn, ple, n, en, ele = visible[k]
        begin, le = start[k]
        options = feasible(pn, ple, n, en, ele)
        actual = n - (ele - le)
        require(begin + n == en and actual in options)
        spans[k] = [min(options), max(options), actual, n]
        for mode, x, d in (
            ("prior", pn - ple, pn),
            ("end", en - ele, en),
            ("actual", actual, n),
        ):
            states[mode][k] = source.choice._classify(x, d)
        possible = {source.choice._classify(x, n) for x in options}
        states["sure"][k] = (
            next(iter(possible)) if len(possible) == 1 else "undetermined"
        )
    routes = {}
    for lane, (lo, hi) in business.items():
        demand = "slow" if lo >= 10 else "fast" if hi <= 2 else "undetermined"
        choices = {mode: pick(demand, lane, d) for mode, d in states.items()}
        # For every feasible unique candidate, realize that candidate at its maximum
        # slow count and every other service at its minimum.
        witnesses = {}
        for selected in lane + source.choice.SHARED:
            values = {k: s[int(selected == k)] for k, s in spans.items()}
            witness = {
                k: source.choice._classify(v, spans[k][3]) for k, v in values.items()
            }
            if pick(demand, lane, witness) == selected:
                witnesses[selected] = [values[k] for k in SIDES]
        routes[lane] = {**choices, "witnesses": witnesses}
    return {"spans": spans, "orders": business, "routes": routes}


def report():
    return [inspect(*obs) for obs in archive()]


def score(rows):
    require(len(rows) == len(source.choice.ORDER) - 1)
    counts = {k: Counter() for k in ("prior", "end", "sure", "actual")}
    for row, tag in zip(rows, source.choice.ORDER[1:], strict=True):
        for lane, out in row["routes"].items():
            truth = (
                None
                if tag == "-" or (lane == "B" and tag == "D")
                else lane
                if tag == "D"
                else tag
            )
            for mode, d in counts.items():
                choice = out[mode]
                if truth is None:
                    d["false" if choice else "clear"] += 1
                else:
                    d["hit" if choice == truth else "wrong" if choice else "hold"] += 1
    return counts


if __name__ == "__main__":
    result = report()
    require(h.get(DOC) == result)
    print(h.encode(score(result)))

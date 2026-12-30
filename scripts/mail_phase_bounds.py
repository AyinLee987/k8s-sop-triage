"""R296. Ask for at most two method totals, keeping unidentified time explicit.

P = B + C + E + R + D, T = R + D, M = E + R. B and D are nonnegative
unmeasured time outside the two methods. Only M and C use monotonic timers.
An upper bound of None means unbounded. An absent result means infeasible.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from scripts import mail_phase_audit as audit

h, need = audit.h, audit.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "MAIL_PHASE_BOUNDS.json"
DIGEST = "14f9a0a89a463f28f7e053655af3321b32b8ebeaa5e4040b8c2f7af088768ab6"
MS = 10**6
LIMIT = 50 * MS
VIEWS = ("logs", "C", "M", "both", "C_then_M", "M_then_C")
DIMS = "CER"


def bounds(p, t, c, m, eps):
    """Return tight marginal bounds, not the Cartesian product of feasible times."""
    need(type(eps) is int and eps >= 0)
    need(all(x is None or (type(x) is int and x >= 0) for x in (c, m)))
    need((p is None) == (t is None))
    minimum = c if c is not None else 0
    if p is None:
        return [[minimum, c], [0, m], [0, m]]
    need(type(p) is type(t) is int)
    # Any lower limit on P can be met by increasing B without changing T.
    budget = p + eps
    low = max(0, t - eps)
    high = t + eps
    if high < low or minimum + low > budget:
        return None
    if m is None:
        # C and E compete for the part before receipt. R can be as large
        # as the whole tail, or zero if D accounts for the entire tail.
        return [
            [minimum, c if c is not None else budget - low],
            [0, budget - minimum - low],
            [0, min(high, budget - minimum)],
        ]
    # R leaves at least max(0, low-R) of external time D after M.
    # Therefore C+M+max(0, low-R) cannot exceed the total budget.
    rmin = max(0, low - (budget - minimum - m))
    rmax = min(m, high)
    if minimum + m > budget or rmin > rmax:
        return None
    return [
        [minimum, c if c is not None else budget - max(m, low)],
        [m - rmax, m - rmin],
        [rmin, rmax],
    ]


def states(intervals):
    if intervals is None:
        return None
    return "".join(
        "+" if lo >= LIMIT else "-" if hi is not None and hi < LIMIT else "?"
        for lo, hi in intervals
    )


def consult(view, p, t, eps, read):
    """Adaptive reads receive only the requested method, never the hidden label."""
    need(view in VIEWS)
    readings = {}

    def infer():
        return bounds(p, t, readings.get("C"), readings.get("M"), eps)

    if view == "logs":
        return infer(), ""
    first = "C" if view == "both" else view[0]
    readings[first] = read(first)
    current = infer()
    if view == "both" or (
        "_then_" in view and current is not None and "?" in states(current)
    ):
        second = "M" if first == "C" else "C"
        readings[second] = read(second)
    return infer(), "".join(readings)


def facts(spans):
    # Validation only. A component cannot be faster than the actual sleep
    # inside it, nor slower than the full method minus the other sleep.
    _, (cart, _, _), (total, pre, post) = spans
    return [[cart, cart], [pre, total - post], [post, total - pre]]


def evaluate(intervals, target, reference):
    s = states(intervals)
    if s is None:
        return {"infeasible": 1}
    need(len(s) == 3 and target in audit.score.ARMS)
    positive = {k for k, v in zip(DIMS, s, strict=True) if v == "+"}
    truth = set(target) & set(DIMS)
    missing = truth - positive
    extra = positive - truth
    contradiction = any(
        flag == "+" and hi < LIMIT or flag == "-" and lo >= LIMIT
        for flag, (lo, hi) in zip(s, reference, strict=True)
    )
    return {
        "infeasible": 0,
        "unknown": int("?" in s),
        "exact": int("?" not in s and not missing and not extra),
        "missing": int(bool(missing)),
        "extra": int(bool(extra)),
        "missing_points": len(missing),
        "extra_points": len(extra),
        "contradiction": int(contradiction),
        "excluded_slow": int(
            any(v == "-" and k in truth for k, v in zip(DIMS, s, strict=True))
        ),
        "partial": int("?" in s and bool(positive)),
        "positive": len(positive),
    }


def loses(prior, after):
    if prior is None:
        return after is not None
    if after is None:
        return True
    return any(v != "?" and v != w for v, w in zip(prior, after, strict=True))


def compare(entries, ms):
    # Bind all slots including withheld control measurements before projecting.
    rows = audit.rows(entries)
    units = [x for x in entries if x["seq"] >= 2]
    details = []
    total = {k: Counter() for k in VIEWS}
    for unit, row in zip(units, rows, strict=True):
        p, t = row["paid_ns"], row["tail_ns"]
        warning = set(audit.clock_check(unit)["reasons"]) - {"threshold"}
        if warning:
            p = t = None

        def read(field, current=unit):
            need(field in ("C", "M"))
            return current["spans"][1 if field == "C" else 2][0]

        raw = {v: consult(v, p, t, ms * MS, read) for v in VIEWS}
        detail = {v: [states(b), used] for v, (b, used) in raw.items()}
        full = detail["both"][0]
        for view, (ranges, used) in raw.items():
            metrics = total[view]
            metrics.update(evaluate(ranges, row["arm"], facts(unit["spans"])))
            own = detail[view][0]
            metrics["reads"] += len(used)
            metrics["early_stop"] += (
                len(used) == 1 and own is not None and "?" not in own
            )
            metrics["differs_from_full"] += own != full
            metrics["lost_vs_full"] += loses(full, own)
            metrics["reversed_on_full"] += loses(own, full)
        details.append(detail)
    result = {k: dict(v) for k, v in total.items()}
    adaptive = [result[k] for k in ("C_then_M", "M_then_C")]
    choice = None
    for i, (view, counts) in enumerate(zip(("C", "M"), adaptive, strict=True)):
        if (
            counts["reads"] + 12 <= adaptive[1 - i]["reads"]
            and not counts["differs_from_full"]
            and not counts.get("contradiction")
            and not counts["infeasible"]
        ):
            choice = view
    return {"totals": result, "first": choice, "rows": details}


def derive():
    entries = audit.check()["entries"]
    return {str(ms): compare(entries, ms) for ms in (0, 20, 50)}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == derive())
    return data


if __name__ == "__main__":
    for ms, v in check().items():
        print(ms, h.encode(v["totals"]))

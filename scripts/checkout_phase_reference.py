"""R171: compare changes in two logged portions of the same checkout RPC.

The client duration bounds a missing interval. It is never substituted for the
post-payment phase. Bounds are conditional on the stated log-clock tolerances.
"""

from __future__ import annotations

from collections import Counter
from statistics import median

from scripts import checkout_resource_replay as capture

receiver = capture.replica
require = capture.require
h = capture.h
MS = capture.MS
ORDER = receiver.choice.ORDER
PHASES = ("pre", "post")
TOLERANCE = (20, 10, 5, 0)
TARGET = {"L": "A", "M": "B", "D": "A", "T": "AB", "-": ""}
FILE = capture.FILE.with_name("CHECKOUT_PHASE_REFERENCE.json")


def group_rows(window):
    """Bind the preflight-checked markers to the same request's duration."""
    result = {side: [] for side in "AB"}
    for record, mark, clock in zip(
        window["payload"][2], window["markers"], window["clocks"], strict=True
    ):
        seq, side, _, _, elapsed, complete = record
        if seq < 2:
            continue
        require(complete is True)
        verdict = receiver.clock.classify(mark, clock, elapsed)
        if verdict["reasons"]:
            portions = None
        else:
            start, paid, sent = mark
            portions = (paid - start, sent - paid)
            # The old 20ms RPC envelope does not imply each portion
            # individually lies inside the call at every smaller tolerance.
            if any(value > elapsed for value in portions):
                portions = None
        result[side].append((elapsed, portions))
    require(all(len(a) == 12 for a in result.values()))
    return result


def constraints(total, portions, ms):
    """Return conservative outer intervals. Disallow impossible elapsed pairs."""
    require(type(ms) is int and ms in TOLERANCE and type(total) is int and total > 0)
    unknown = ((0, total), (0, total))
    if portions is None:
        return unknown
    require(len(portions) == 2 and all(type(t) is int and t > 0 for t in portions))
    bounds = tuple(
        (max(0, value - ms * MS), min(total, value + ms * MS)) for value in portions
    )
    if sum(a for a, _ in bounds) > total:
        return unknown
    return bounds


def medians(samples, ms):
    require(len(samples) == 12)
    ranges = [constraints(t, p, ms) for t, p in samples]
    out = {}
    for i, phase in enumerate(PHASES):
        out[phase] = [median(v[i][j] for v in ranges) for j in (0, 1)]
    out["unknown"] = sum(
        row == ((0, t), (0, t)) for (t, _), row in zip(samples, ranges, strict=True)
    )
    out["rejected"] = sum(p is None for _, p in samples)
    return out


def compare(treatment, reference):
    """A robust increase must exceed both zero and the other phase's upper change."""
    step = {}
    for name in PHASES:
        a, b = treatment[name]
        x, y = reference[name]
        require(0 <= a <= b and 0 <= x <= y)
        step[name] = [a - y, b - x]
    pick = None
    for key, other in (PHASES, PHASES[::-1]):
        if step[key][0] > max(0, step[other][1]):
            require(pick is None)
            pick = key
    return dict(**step, choice=pick)


def comparisons(rows):
    require(len(rows) == len(ORDER))
    output = []
    controls = [i for i, code in enumerate(ORDER) if code == "-"]
    for i, target in enumerate(ORDER):
        for side in TARGET[target]:
            prior = max(c for c in controls if c < i)
            later = min(c for c in controls if c > i)
            row = rows[i][side]
            alt = rows[i]["B" if side == "A" else "A"]
            early = compare(row, rows[prior][side])
            late = compare(row, rows[later][side])
            parallel = compare(row, alt)
            same = early["choice"] if early["choice"] == late["choice"] else None
            flip = bool(same and parallel["choice"] and same != parallel["choice"])
            output.append(
                {
                    "window": i + 1,
                    "side": side,
                    "target": target,
                    "controls": [prior + 1, later + 1],
                    "earlier": early,
                    "later": late,
                    "parallel": parallel,
                    "same": same,
                    "flip": flip,
                }
            )
    return output


def measure(orders):
    # Validate identities available in the public format, all windows, and RPC bindings.
    receiver.replay(orders)
    groups = [group_rows(w) for w in orders["windows"]]
    summary = {}
    for ms in TOLERANCE:
        rows = [
            {side: medians(sample, ms) for side, sample in g.items()} for g in groups
        ]
        summary[str(ms)] = {"rows": rows, "comparisons": comparisons(rows)}
    return summary


def overview(study):
    output = {}
    for run, levels in study.items():
        series = {}
        for margin, observed in levels.items():
            decisions = observed["comparisons"]
            local = [r for r in decisions if r["target"] in "LM"]
            require(len(local) == 4)
            flips = [r for r in local if r["flip"]]
            series[margin] = {
                "rejected": sum(
                    x["rejected"] for w in observed["rows"] for x in w.values()
                ),
                "unrestricted": sum(
                    x["unknown"] for w in observed["rows"] for x in w.values()
                ),
                "checkout": [
                    [
                        r["window"],
                        r["earlier"]["choice"],
                        r["later"]["choice"],
                        r["parallel"]["choice"],
                    ]
                    for r in local
                ],
                "other": [
                    [r["window"], r["side"], r["same"], r["parallel"]["choice"]]
                    for r in decisions
                    if r not in local
                ],
                "flips": [r["window"] for r in flips],
                "direction": dict(Counter(r["same"] for r in flips)),
            }
        output[run] = series
    primary = [v["20"]["direction"] for v in output.values()]
    require(len(primary) == 2)
    passed = any(all(c.get(phase, 0) >= 2 for c in primary) for phase in PHASES)
    return {"batches": output, "passed": passed}


def from_archives():
    read = receiver.timing.read
    first = read(receiver.FILE)
    second = read(capture.FILE)
    capture.analyze(second)
    return {"R166": measure(first), "R169": measure(second["orders"])}


if __name__ == "__main__":
    result = from_archives()
    require(result == h.get(FILE))
    print(h.encode(overview(result)))

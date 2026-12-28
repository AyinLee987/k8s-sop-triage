"""Find pairs of serial checkout delays that an archived follow-up could not distinguish.

These are exact excess times, not a simulation of service latencies. All events
are assumed to be aligned to the same clock for a single successful order.
"""

from __future__ import annotations

import argparse
import csv
import sys
from itertools import combinations, pairwise
from pathlib import Path

HASH = "7ecf123aed35752c5930c3c8a858293ea7d5f623b9f9daa92a2a89f1c9df4346"
# Coordinates outside the two log lines may change client durations.
TIMELINE = (
    "cart_begin",
    "cart_entry",
    "start",
    "redis_send",
    "redis_start",
    "redis_end",
    "redis_recv",
    "store_return",
    "work_done",
    "E",
    "cart_send",
    "cart_recv",
    "R",
    "S",
    "mail_send",
    "mail_recv",
    "end",
    "mail_end",
)
INNER = TIMELINE[TIMELINE.index("start") : TIMELINE.index("end") + 1]
MARKS = ("start", "E", "R", "S", "end")


def patterns(k):
    if type(k) is not int or k not in (1, 2):
        raise ValueError("expected one or two waits")
    return [
        tuple(200 // k if i in ix else 0 for i in range(4))
        for ix in combinations(range(4), k)
    ]


def plans():
    panels = {
        "lines": frozenset(),
        "client": frozenset(["totals"]),
        "checkout": frozenset("RS"),
        "all": frozenset("ERS"),
    }
    # The same-order logs, including the email entry, are available in every view.
    wire = {"cart_send", "cart_recv", "mail_send", "mail_recv"}
    redis = {"redis_send", "redis_start", "redis_end", "redis_recv"}
    for n in range(1, 9):
        if n <= 4:
            base = wire | {"R", "S"}
            strict = base | ({"work_done"} if n == 1 else set())
            wide = base | ({"E"} if n == 1 else set())
        else:
            specific = {
                5: {"store_return"},
                6: {"cart_send"},
                7: {"cart_entry", "E"},
                8: {"store_return"},
            }[n]
            base = redis | specific | {"mail_recv"}
            strict = base | {"cart_recv", "mail_send"}
            wide = base | {"R", "S"}
        panels[f"{n}-strict"] = frozenset(strict)
        panels[f"{n}-wide"] = frozenset(wide)
    return panels


def check_view(view):
    if not view.issubset(set(INNER) | {"totals", "cart_entry"}):
        raise ValueError("unknown probe")


def observe(times, view):
    check_view(view)
    if any(times[b] < times[a] for a, b in pairwise(TIMELINE)):
        raise ValueError("out-of-order measurements")
    result = {k: times[k] for k in TIMELINE if k in view or k in ("start", "end")}
    if "totals" in view:
        result["totals"] = (
            times["R"] - times["cart_begin"],
            times["mail_end"] - times["S"],
        )
    return result


def coordinates(profile):
    if (
        len(profile) != 4
        or any(type(d) is not int or d < 0 for d in profile)
        or sum(profile) != 200
    ):
        raise ValueError("expected four nonnegative delays totalling 200 ms")
    return {name: sum(profile[:i]) for i, name in enumerate(MARKS)}


def ranges(profile):
    coords = coordinates(profile)
    lo = 0
    limits = {}
    for name in INNER:
        if name in coords:
            lo = coords[name]
        limits[name] = lo
    hi = 200
    for name in reversed(INNER):
        if name in coords:
            hi = coords[name]
        limits[name] = (limits[name], hi)
    return limits


def witness(left, right, view):
    """Return two possible timelines with identical observations, or None if impossible.

    Between fixed boundaries every extra event may be anywhere in its segment.
    A common reading must lie in the intersection of its two time intervals.
    The lower endpoints are monotone, so choosing their maximum at every
    observed event satisfies all order constraints at once. Remaining events
    can be filled by carrying the latest lower bound forward. Outside slack
    makes both client totals 200 ms without altering any inner observation.
    """
    check_view(view)
    limits = [ranges(left), ranges(right)]
    shared = {}
    for name in INNER:
        if name not in view:
            continue
        start = max(x[name][0] for x in limits)
        if start > min(x[name][1] for x in limits):
            return None
        shared[name] = start
    outputs = []
    for bounds in limits:
        times = {}
        t = 0
        for name, (lo, hi) in bounds.items():
            t = shared.get(name, max(t, lo))
            if not lo <= t <= hi:
                raise AssertionError("non-monotone bound")
            times[name] = t
        times.update(
            cart_begin=times["R"] - 200, cart_entry=0, mail_end=times["S"] + 200
        )
        outputs.append(times)
    if observe(outputs[0], view) != observe(outputs[1], view):
        raise AssertionError("invalid counterexample")
    return tuple(outputs)


def coarse(p):
    return p[0] + p[1], p[2], p[3]


def stats(k, view):
    bad = set()
    pairs = separate = across = resolved = 0
    for left, right in combinations(patterns(k), 2):
        pairs += 1
        different = witness(left, right, view) is None
        separate += different
        if not different:
            bad.update([left, right])
        if coarse(left) != coarse(right):
            across += 1
            resolved += different
    return {
        "pairs": pairs,
        "separate": separate,
        "unique": len(patterns(k)) - len(bad),
        "across": across,
        "resolved": resolved,
    }


def supplements(view):
    remaining = sorted(set("ERS") - view)
    for count in range(len(remaining) + 1):
        found = []
        for new in combinations(remaining, count):
            if all(
                stats(k, view.union(new))["unique"] == len(patterns(k)) for k in (1, 2)
            ):
                found.append("".join(new) or "-")
        if found:
            return "|".join(found)
    raise AssertionError("even full observations do not suffice")


def verify_sources(lab, root):
    from scripts import handoff_route_trial as rt
    from scripts.harness_session import digest, get

    rt.execute(lab, root)
    values = []
    for b, jobs in enumerate(get(root / "design.json")["jobs"], 1):
        for slot, (case, author, arm, rep, _) in enumerate(jobs):
            if case == "FV07" and arm in ("standard", "split"):
                record = get(root / f"block-{b}" / f"slot-{slot:03d}" / "session.json")
                entry = record["result"]["2"]
                if entry["decision"] != "wait" or not entry["has_probe"]:
                    raise ValueError("not an active follow-up")
                values.append((author, arm, rep, entry["next_probe"]))
    if len(values) != 8 or digest(sorted(values)) != HASH:
        raise ValueError("archived probes changed")


def rows():
    for name, view in plans().items():
        missing = supplements(view)
        for k in (1, 2):
            yield {"view": name, "waits": k, **stats(k, view), "add": missing}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--verify", type=Path, nargs=2, metavar=("LAB", "ROUTES"))
    args = cli.parse_args()
    if args.verify:
        verify_sources(*args.verify)
    result = list(rows())
    writer = csv.DictWriter(sys.stdout, fieldnames=list(result[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(result)


if __name__ == "__main__":
    main()

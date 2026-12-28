"""Use simultaneous or already completed traffic to bound one-way waits.

All times in microseconds. The conditions concern the two laboratory taps,
not physical packet transmission or a wall clock. The N clock sets the scale.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import currency_boundaries as lab

POLICIES = ("alone", "other_x", "all", "ready", "previous", "calibration", "synced")
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Clock:
    error: int = 1000
    ppm: int = 100
    ttl: int = 2_000_000

    def __post_init__(self):
        if any(type(v) is not int or v < 0 for v in (self.error, self.ppm, self.ttl)):
            raise ValueError("invalid clock uncertainty")


@dataclass(frozen=True)
class Flow:
    # The pair identifies the lifetime of both clocks; it is not a service name.
    domain: tuple[str, str]
    edge: str
    stream: int
    n_send: int
    n_recv: int
    f_recv: int
    f_send: int

    def __post_init__(self):
        if not (
            type(self.domain) is tuple
            and len(self.domain) == 2
            and all(type(k) is str and k for k in self.domain)
            and self.edge in lab.EDGES
            and type(self.stream) is int
            and self.stream > 0
            and self.stream % 2 == 1
            and all(
                type(x) is int
                for x in (self.n_send, self.n_recv, self.f_recv, self.f_send)
            )
            and self.n_send <= self.n_recv
            and self.f_recv <= self.f_send
        ):
            raise ValueError("invalid flow")

    @property
    def a(self):
        return self.f_recv - self.n_send

    @property
    def b(self):
        return self.n_recv - self.f_send


def obs(k, data, shift, isolated):
    n, f = data[k]["taps"]
    if n["stream"] != f["stream"]:
        raise ValueError("inconsistent stream")
    suffix = k if isolated else "common"
    return Flow(
        ("N/" + suffix, "F/" + suffix),
        k,
        n["stream"],
        *(round(x * 1000) for x in n["stamps"]),
        *(round(x * 1000) + shift for x in f["stamps"]),
    )


def estimate(target, refs, clock, *, fixed=None):
    """Conservative intersection: widen for error and relative drift before borrowing."""
    if any(r.domain != target.domain for r in refs):
        return None
    points = [target, *refs]
    if len({(f.edge, f.stream) for f in points}) != len(points):
        return None
    # An expiry leaves only the target's own possible range.
    bound = 2 * clock.error
    lo = hi = None
    for r in points:
        if r != target and abs(target.n_recv - r.n_recv) + bound > clock.ttl:
            continue
        # Assuming causal containment, both remote events are inside their
        # respective near intervals. Cover any pair across those intervals.
        extent = max(r.n_recv, target.n_recv) - min(r.n_send, target.n_send) + bound
        drift = (extent * clock.ppm + 999_999) // 1_000_000
        left = -r.b - bound - drift
        right = r.a + bound + drift
        lo = left if lo is None else max(lo, left)
        hi = right if hi is None else min(hi, right)
    if fixed is not None:
        if type(fixed) is not int:
            raise ValueError("expected a known offset")
        lo = max(lo, fixed)
        hi = min(hi, fixed)
    if lo > hi:
        return None
    up = (max(0, target.a - bound - hi), target.a + bound - lo)
    down = (max(0, target.b - bound + lo), target.b + bound + hi)
    if any(y < x for x, y in (up, down)):
        return None
    return up, down


def direction(bounds):
    if bounds is None:
        return UNKNOWN
    flags = []
    for lo, hi in bounds:
        if hi <= 40_000:
            flags.append(False)
        elif lo >= 100_000:
            flags.append(True)
        else:
            return UNKNOWN
    return {
        (False, False): "neither",
        (True, False): "request",
        (False, True): "response",
        (True, True): "both",
    }[tuple(flags)]


def policies(batch, previous, calibration, k, clock, shift):
    t = batch[k]
    peers = [f for f in batch.values() if f.edge != k and f.domain == t.domain]
    past = previous[k]
    baseline = calibration[k]
    if not (
        all(name == item.edge for name, item in batch.items())
        and past.edge == baseline.edge == k
        and past.domain == baseline.domain == t.domain
        and past.n_recv <= t.n_send
        and baseline.n_recv <= t.n_send
        and past.stream < t.stream
        and baseline.stream < t.stream
    ):
        raise ValueError("noncausal history")
    refs = {
        "alone": [],
        "other_x": [f for f in peers if f.edge in lab.X],
        "all": peers,
        # Timing availability is simulated. The actual tap reader collects
        # complete batches. Include the worst-case error of both readings.
        "ready": [f for f in peers if f.n_recv + 2 * clock.error <= t.n_recv],
        "previous": [past],
        "calibration": [baseline],
        "synced": [],
    }
    decisions = {}
    for name in POLICIES:
        bounds = estimate(
            t, refs[name], clock, fixed=shift if name == "synced" else None
        )
        decisions[name] = direction(bounds)
    extra = max(f.n_recv for f in [t, *peers]) - t.n_recv
    return decisions, extra


def evaluate(archive, *, shift=1_250_000, clock=Clock(), isolated=False):
    _, checked = lab.evaluate(archive)
    if len(checked) != 66 or any(r["defects"] for r in checked):
        raise ValueError("not the validated boundary sample")
    prev = cal = None
    out = []
    for row in archive["observed"]["rows"]:
        data = row["measurements"]
        visible = {k: obs(k, data, shift, isolated) for k in lab.EDGES}
        if row["phase"] == "calibration":
            cal = visible
        if row["phase"] == "trial":
            for k in lab.X:
                decisions, extra = policies(visible, prev, cal, k, clock, shift)
                expected = {
                    "up": "request",
                    "down": "response",
                    "long": "request",
                    "double": "request",
                }.get(row["mode"], "neither")
                # Post hoc only: the original monotonic clock is common to
                # these workers. No common-clock values enter unsynced policies.
                measured = obs(k, data, 0, False)
                if (
                    direction(((measured.a, measured.a), (measured.b, measured.b)))
                    != expected
                ):
                    raise ValueError(
                        "direction differs from observed same-clock timestamps"
                    )
                out.append(
                    {
                        "id": row["id"],
                        "edge": k,
                        "expected": expected,
                        "decisions": decisions,
                        "wait_us": extra,
                    }
                )
        prev = visible
    return out


def score(rows, edge, policy):
    stats = Counter(
        n=0, slow=0, correct=0, wrong=0, unknown=0, extra=0, unknown_other=0
    )
    for row in rows:
        if row["edge"] != edge:
            continue
        stats["n"] += 1
        decision = row["decisions"][policy]
        if row["expected"] == "neither":
            stats["unknown_other"] += decision == UNKNOWN
            stats["extra"] += decision not in (UNKNOWN, "neither")
        else:
            stats["slow"] += 1
            if decision == UNKNOWN:
                stats["unknown"] += 1
            elif decision == row["expected"]:
                stats["correct"] += 1
            else:
                stats["wrong"] += 1
    return dict(stats)


def summary(archive):
    base = evaluate(archive)
    for shift in (0, -740_000):
        if evaluate(archive, shift=shift) != base:
            raise ValueError("clock translation changed results")
    result = {}
    for name, options in (
        ("main", {}),
        ("independent", {"isolated": True}),
        ("long_ttl", {"clock": Clock(ttl=30_000_000)}),
        ("wide_error", {"clock": Clock(error=10_000)}),
    ):
        rows = evaluate(archive, **options) if options else base
        result[name] = {}
        for k in lab.X:
            waits = [r["wait_us"] for r in rows if r["edge"] == k]
            result[name][k] = {
                "scores": {p: score(rows, k, p) for p in POLICIES},
                "wait_all_us": {
                    "nonzero": sum(v > 0 for v in waits),
                    "median": statistics.median(waits),
                    "maximum": max(waits),
                },
            }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", default=lab.SAMPLE, type=Path)
    args = parser.parse_args()
    print(json.dumps(summary(lab.load(args.sample))))


if __name__ == "__main__":
    main()

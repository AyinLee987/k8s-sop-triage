"""Offline Liveness counter windows. Only projected, complete samples are supported.

Inputs are per-node and per-workload. A Frame projects only one namespace,
pod name, container and probe_type=Liveness. 'success', 'failed', 'unknown'
are prober_probe_total by result and pod_uid. count, total, le and inf
are prober_probe_duration_seconds count/sum/bucket{le="0.1"}/bucket{le="+Inf"}.
The histogram lacks UID. The caller must reject duplicates and ambiguous
matches, bind the workload and process epoch, and certify snapshot coverage.
This study generates projections locally. It does not connect to a kubelet.
"""

from __future__ import annotations

import csv
import math
import sys
from dataclasses import asdict, dataclass, replace
from pathlib import Path

LIMIT = 0.1
EPS = 1e-8
PAPER = Path(__file__).resolve().parents[1] / "docs" / "LIVENESS_WINDOWS.csv"


@dataclass(frozen=True)
class Frame:
    node: str
    epoch: str
    pod: str
    uid: str
    container: str
    cid: str
    restarts: int
    at: int
    success: int
    failed: int | None
    unknown: int | None
    count: int
    total: float
    le: int
    inf: int
    complete: bool = True

    @property
    def clock(self):
        return self.node, self.epoch, self.at

    @property
    def identity(self):
        return (
            self.node,
            self.epoch,
            self.pod,
            self.uid,
            self.container,
            self.cid,
            self.restarts,
        )


@dataclass(frozen=True)
class View:
    state: str
    reason: str = ""
    failures: int | None = None
    unknowns: int | None = None
    n: int | None = None
    slow: int | None = None
    cumulative_ms: float | None = None
    mean_ms: float | None = None


def natural(x):
    return type(x) is int and 0 <= x < 2**53


def delta(before, after):
    if after is None and before is not None:
        raise ValueError("lost_result")
    change = (after or 0) - (before or 0)
    if change < 0:
        raise ValueError("counter_reset")
    return change


def validate(f):
    if f.complete is not True:
        raise ValueError("incomplete")
    if any(type(v) is not str or not v.strip() for v in f.identity[:-1]):
        raise ValueError("unbound")
    for v in (f.restarts, f.at, f.success, f.count, f.le, f.inf):
        if not natural(v):
            raise ValueError("invalid_count")
    for v in (f.unknown, f.failed):
        if v is not None and not natural(v):
            raise ValueError("invalid_count")
    if (
        type(f.total) not in (int, float)
        or not 0 <= f.total < 2**53
        or not math.isfinite(f.total)
    ):
        raise ValueError("invalid_sum")


def reconcile(n, le, inf, total, observed):
    if inf != n or n != observed or not 0 <= le <= n:
        raise ValueError("unbalanced")
    slow = n - le
    if total < 0 or (not n and total != 0):
        raise ValueError("invalid_sum")
    if slow and total <= slow * LIMIT + EPS:
        raise ValueError("sum_too_low_or_ambiguous")
    if not slow and total > n * LIMIT + EPS:
        raise ValueError("sum_too_high")
    return slow


def window(a, b):
    n = b.count - a.count
    seconds = b.total - a.total
    if b.at <= a.at or seconds < 0:
        raise ValueError("time_or_sum_reset")
    failures = delta(a.failed, b.failed)
    unknowns = delta(a.unknown, b.unknown)
    successes = delta(a.success, b.success)
    slow = reconcile(n, b.le - a.le, b.inf - a.inf, seconds, successes + unknowns)
    if failures:
        raise ValueError("failed")
    if unknowns:
        raise ValueError("unknown")
    if successes < 3:
        raise ValueError("short")
    return n, slow, seconds


def analyze(frames):
    """Compare completed probe observations; no inference about cause or onset."""
    flags = {}
    try:
        frames = tuple(frames)
        a, b, c = frames
        for f in frames:
            validate(f)
        if a.identity != b.identity or b.identity != c.identity:
            raise ValueError("identity_changed")
        if not a.at < b.at < c.at:
            raise ValueError("time_order")
        flags["failures"] = delta(b.failed, c.failed)
        flags["unknowns"] = delta(b.unknown, c.unknown)
        for f in frames:
            reconcile(f.count, f.le, f.inf, f.total, f.success + (f.unknown or 0))
        if window(a, b)[1]:
            raise ValueError("unstable_reference")
        n, slow, seconds = window(b, c)
    except ValueError as err:
        return View("invalid", str(err), **flags)
    state = (
        "none"
        if not slow
        else "all"
        if slow == n
        else "majority"
        if 2 * slow > n
        else "minority"
    )
    return View(
        state,
        **flags,
        n=n,
        slow=slow,
        cumulative_ms=round(1000 * c.total / c.count, 6),
        mean_ms=round(1000 * seconds / n, 6),
    )


def paired(cart, redis):
    if (
        len(cart) != 3
        or len(redis) != 3
        or any(
            i.clock != j.clock or i.uid == j.uid or i.pod == j.pod
            for i, j in zip(cart, redis, strict=True)
        )
    ):
        raise ValueError("need two distinct targets on one scrape schedule")
    return analyze(cart), analyze(redis)


def fixture(ms, *, lane="cart", reference=None, end=60):
    """Synthetic counters. None is a failed probe and '?' is unknown (2ms)."""
    if lane not in ("cart", "redis"):
        raise ValueError("unknown test target")

    def advance(f, values, at):
        samples = [2 if v == "?" else v for v in values if v is not None]
        nf = values.count(None)
        nu = values.count("?")
        n = len(samples)
        return replace(
            f,
            at=at,
            success=f.success + n - nu,
            failed=((f.failed or 0) + nf or None),
            unknown=((f.unknown or 0) + nu or None),
            count=f.count + n,
            inf=f.inf + n,
            le=f.le + sum(t <= 100 for t in samples),
            total=f.total + sum(samples) / 1000,
        )

    # 600 older completions over a long period to test lifetime dilution.
    first = Frame(
        "lab",
        "epoch-1",
        lane,
        lane + "-1",
        "server" if lane == "cart" else "redis",
        lane + "-cid",
        0,
        0,
        600,
        None,
        None,
        600,
        1.2,
        600,
        600,
    )
    if reference is None:
        reference = [2] * (3 if lane == "cart" else 6)
    base = advance(first, reference, 30)
    return first, base, advance(base, ms, end)


def controls():
    fast = [2] * 3
    steady = [200] * 3
    quick = [2] * 6
    heavy = [200] * 6
    # All rows are stipulated completion sequences, not observed injections.
    for name, x, y in [
        ("normal", fast, quick),
        ("business_only", fast, quick),
        ("cart_path", steady, quick),
        ("redis_path", fast, heavy),
        ("both_paths", steady, heavy),
        ("one_spike", [2, 2, 596], quick),
        ("boundary", [100, 100, 100], quick),
        ("short_burst", [200, 200, 2], quick),
        ("recovery", [200, 200, 2, 2, 2, 2], quick * 2),
        ("shared_pause_sampled_by_cart", [200, 200, 2], quick),
        ("started_before_boundary", [200, 2, 2], quick),
        ("started_inside", [200, 2, 2], quick),
        ("worker_specific", fast, heavy),
        ("failure", fast, [2, None, 2, 2, None, 2]),
        ("unknown", fast, [2, 2, 2, 2, "?", 2]),
        ("too_few", [2, 2], quick),
    ]:
        end = 90 if name == "recovery" else 60
        yield name, fixture(x, end=end), fixture(y, lane="redis", end=end)
    cart = fixture(steady)
    a, b, c = fixture(heavy, lane="redis")
    for name, changes in [
        ("new_uid", {"uid": "next"}),
        ("new_kubelet", {"epoch": "epoch-2"}),
        ("new_container", {"cid": "other", "restarts": 1}),
        ("missing_bucket", {"complete": False}),
        ("split_update", {"success": c.success + 1}),
        ("bad_upper_bound", {"inf": c.inf + 1}),
        ("bucket_decrease", {"le": c.le - 1}),
        ("impossible_sum", {"total": b.total + 0.11}),
        ("reset", {"count": 1, "inf": 1, "success": 1, "le": 1, "total": 0.002}),
    ]:
        # For a changed node epoch both sides see the new value.
        x = (
            (*cart[:2], replace(cart[-1], epoch="epoch-2"))
            if name == "new_kubelet"
            else cart
        )
        yield name, x, (a, b, replace(c, **changes))
    yield "bad_reference", fixture(steady, reference=[2, 200, 2]), (a, b, c)


def rows():
    for name, x, y in controls():
        for route, v in zip(("cart", "redis"), paired(x, y), strict=True):
            yield {
                "control": name,
                "route": route,
                "seconds": x[2].at - x[1].at,
                **asdict(v),
            }


def main():
    result = list(rows())
    writer = csv.DictWriter(sys.stdout, fieldnames=list(result[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(result)


if __name__ == "__main__":
    main()

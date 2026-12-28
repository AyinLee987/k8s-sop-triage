"""Offline R51 probes for two containers in a single, independently bound Pod."""

from __future__ import annotations

from itertools import pairwise

from scripts import liveness_projection as projection
from scripts.liveness_windows import Frame, delta, reconcile, validate, window

CONTAINERS = {"cart": "server", "redis": "redis"}


def project(page: str, namespace: str, pod: str, uid: str) -> dict:
    """Extract one page. R48's projector expects a fixed namespace internally."""
    if not all(isinstance(s, str) and s.strip() for s in (page, namespace, pod, uid)):
        raise ValueError("missing page or target")
    selected = []
    for line in page.splitlines():
        if line.split("{", 1)[0] not in projection.KNOWN:
            continue
        _, labels, _ = projection.parse(line)
        if labels["namespace"] == namespace and labels["pod"] == pod:
            # Filter first so the original boutique namespace can never fill gaps.
            selected.append(
                line.replace(f'namespace="{namespace}"', 'namespace="boutique"')
            )
    scoped = "\n".join(selected)
    return {
        lane: projection.project(scoped, pod=pod, container=name, uid=uid)
        for lane, name in CONTAINERS.items()
    }


def _check_series(frames, container):
    for f in frames:
        if not isinstance(f, Frame) or f.container != container:
            raise ValueError("unexpected container")
        validate(f)
        if f.identity != frames[0].identity:
            raise ValueError("identity changed")
        reconcile(f.count, f.le, f.inf, f.total, f.success + (f.unknown or 0))

    # Check continuity through the two gaps without counting those observations.
    for a, b in pairwise(frames):
        if b.at <= a.at:
            raise ValueError("time order")
        delta(a.failed, b.failed)
        observed = delta(a.success, b.success) + delta(a.unknown, b.unknown)
        reconcile(
            b.count - a.count, b.le - a.le, b.inf - a.inf, b.total - a.total, observed
        )


def _reading(route, interval, a, b):
    reason = ""
    try:
        n, slow, seconds = window(a, b)
    except ValueError as exc:
        # Preserve measured counts even if this window cannot support the claim.
        reason = str(exc)
        if reason not in {"short", "failed", "unknown"}:
            raise
        n = b.count - a.count
        slow = n - (b.le - a.le)
        seconds = b.total - a.total
    return {
        "route": route,
        "interval": interval,
        "elapsed_ms": b.at - a.at,
        "observed": n,
        "successes": b.success - a.success,
        "failures": delta(a.failed, b.failed),
        "unknowns": delta(a.unknown, b.unknown),
        "above_100ms": slow,
        "mean_ms": round(1000 * seconds / n, 6) if n else None,
        "reason": reason,
    }


def assess(cart: list[Frame], redis: list[Frame]) -> dict:
    """Assess probes only. The caller checks the experiment timing and business data."""
    if len(cart) != 6 or len(redis) != 6:
        raise ValueError("need six paired pages")
    lanes = {"cart": cart, "redis": redis}
    for lane, series in lanes.items():
        _check_series(series, CONTAINERS[lane])
    for a, b in zip(cart, redis, strict=True):
        if a.clock != b.clock or a.pod != b.pod or a.uid != b.uid or a.cid == b.cid:
            raise ValueError("need two distinct containers on the same Pod and page")

    windows = [
        _reading(lane, i // 2 + 1, series[i], series[i + 1])
        for i in (0, 2, 4)
        for lane, series in lanes.items()
    ]
    return {
        "supported": all(not r["reason"] and not r["above_100ms"] for r in windows),
        "windows": windows,
    }

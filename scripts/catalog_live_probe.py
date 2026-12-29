"""Offline R142 liveness observations from one kubelet /metrics/probes page at a time.

The caller checks the node, container ID, restarts, timing and business traffic.
Counter agreement cannot detect a reset that catches up between two reads.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal

from scripts.liveness_projection import project
from scripts.liveness_windows import delta, natural, reconcile

MARKER = "process_start_time_seconds"
MARKER_LINE = re.compile(rf"\s*{MARKER}\b")
NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?")
IDENTITY = ("namespace", "pod", "container", "uid", "epoch")
COUNTERS = ("count", "le", "inf", "success", "failed", "unknown")


def _epoch(value: str) -> str:
    # Keep exact decimal identity even when binary floats would compare equal.
    if not NUMBER.fullmatch(value) or not 0 < float(value) < math.inf:
        raise ValueError("invalid process marker")
    plain = format(Decimal(value), "f")
    return plain.rstrip("0").rstrip(".") if "." in plain else plain


def _check(sample: dict) -> None:
    if type(sample) is not dict or sample.keys() != {*IDENTITY, *COUNTERS, "total"}:
        raise ValueError("incomplete snapshot")
    for key in IDENTITY:
        value = sample[key]
        if type(value) is not str or not value or value != value.strip():
            raise ValueError("unbound target")
    if _epoch(sample["epoch"]) != sample["epoch"]:
        raise ValueError("noncanonical process marker")
    for key in COUNTERS:
        if key in ("failed", "unknown") and sample[key] is None:
            continue
        if not natural(sample[key]):
            raise ValueError("invalid counter")
    seconds = sample["total"]
    if type(seconds) not in (int, float) or not 0 <= seconds < 2**53:
        raise ValueError("invalid duration")
    reconcile(
        sample["count"],
        sample["le"],
        sample["inf"],
        seconds,
        sample["success"] + (sample["unknown"] or 0),
    )


def read(page: str, *, pod: str, container: str, uid: str, namespace: str) -> dict:
    """Bind the histogram, UID-bearing results and process marker on this page."""
    if not isinstance(page, str) or not page:
        raise ValueError("missing page")
    markers = [line.split() for line in page.splitlines() if MARKER_LINE.match(line)]
    if len(markers) != 1 or len(markers[0]) != 2 or markers[0][0] != MARKER:
        raise ValueError("missing or ambiguous process marker")
    target = {"namespace": namespace, "pod": pod, "container": container, "uid": uid}
    sample = {**target, "epoch": _epoch(markers[0][1]), **project(page, **target)}
    _check(sample)
    return sample


def _interval(a: dict, b: dict) -> dict:
    if any(a[key] != b[key] for key in IDENTITY):
        raise ValueError("identity_changed")
    changes = {key: delta(a[key], b[key]) for key in COUNTERS}
    changes["total"] = b["total"] - a["total"]
    changes["slow"] = reconcile(
        changes["count"],
        changes["le"],
        changes["inf"],
        changes["total"],
        changes["success"] + changes["unknown"],
    )
    return changes


def compare(start: dict, end: dict, *, previous: dict | None = None) -> dict:
    """Check continuity from the prior end, then classify only this window."""
    result = {"valid": False, "decision": "undetermined", "reason": ""}
    result.update(dict.fromkeys((*COUNTERS, "total", "slow")))
    try:
        _check(start)
        _check(end)
        if previous is not None:
            _check(previous)
            _interval(previous, start)
        result.update(_interval(start, end))
    except ValueError as error:
        result["reason"] = str(error)
        return result

    if result["failed"]:
        result["reason"] = "failed"
    elif result["unknown"]:
        result["reason"] = "unknown"
    elif result["success"] < 4:
        result["reason"] = "short"
    else:
        result["valid"] = True
        if 5 * result["slow"] >= 4 * result["count"]:
            result["decision"] = "slow"
        elif 5 * result["slow"] <= result["count"]:
            result["decision"] = "fast"
    return result

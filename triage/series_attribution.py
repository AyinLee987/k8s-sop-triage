"""Counterexamples to assigning an entire pre-payment interval to network latency.

A numeric witness is a hypothetical decomposition of a printed total. It
does not estimate the three real durations or weigh other evidence in the report.
"""

from __future__ import annotations

from triage import cart_claim, dispatch_review, series_coverage, trajectory


def partitions(ms):
    """Let each leg dominate in turn while keeping the other two strictly positive."""
    if type(ms) is not int or not 5 <= ms <= 999_999_999:
        return None
    return [[ms - 2 if i == k else 1 for i in range(3)] for k in range(3)]


def check(pending, turn):
    """Flag only an explicit network mechanism with one printed series in the same cause."""
    try:
        if type(turn) is not int or turn <= 0 or not (report := cart_claim._report(pending)):
            return None
        series = list(series_coverage._lists(report))
        if len(series) != 1:
            return None
        basis, values = series[0]
        offset = int(basis.split(".")[1])
        root = report["root_causes"][offset]
        services = trajectory.object_services(root["object"])
        if (
            root.get("mechanism") != "network"
            or not services
            or set(services) - {"checkoutservice", "paymentservice"}
            or not all(partitions(v) for v in values)
        ):
            return None
        middle = sorted(values)[len(values) // 2]
        return {
            "turn": turn,
            "field": f"root_causes.{offset}.mechanism",
            "basis": basis,
            "state": "check_independent_evidence",
            "count": len(values),
            "median_ms": middle,
            "hypothetical_ms": partitions(middle),
        }
    except dispatch_review._INVALID:
        return None

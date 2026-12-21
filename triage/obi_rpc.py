"""Local-only RPC bounds from one Prometheus instant query returning raw samples.

Each output row describes only the increments between its own observed scrape
endpoints. No extrapolation, cross-series join or matching of individual calls.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from itertools import pairwise

from triage import holmes_io

QUERY = (
    '{__name__=~"rpc_(client|server)_call_duration_seconds_(count|bucket)",'
    'k8s_namespace_name="boutique",'
    'k8s_deployment_name=~"frontend|recommendationservice|checkoutservice|productcatalogservice",'
    'rpc_system_name="grpc",'
    'rpc_method=~"hipstershop[.](RecommendationService/ListRecommendations|ProductCatalogService/(GetProduct|ListProducts))|_OTHER|",'
    'le=~"0[.]1|0[.]25|[+]Inf|"}[2m]'
)
_METHODS = {
    "hipstershop.RecommendationService/ListRecommendations": "ListRecommendations",
    "hipstershop.ProductCatalogService/ListProducts": "ListProducts",
    "hipstershop.ProductCatalogService/GetProduct": "GetProduct",
    "_OTHER": "unresolved",
    "": "unresolved",
}
_DEPLOYMENTS = ("frontend", "recommendationservice", "checkoutservice", "productcatalogservice")
_METRIC = re.compile(r"rpc_(client|server)_call_duration_seconds_(count|bucket)")
_BUCKETS = {"0.1", "0.25", "+Inf"}
_CODES = frozenset(
    [
        "CANCELLED",
        "UNKNOWN",
        "INVALID_ARGUMENT",
        "DEADLINE_EXCEEDED",
        "NOT_FOUND",
        "ALREADY_EXISTS",
        "PERMISSION_DENIED",
        "RESOURCE_EXHAUSTED",
        "FAILED_PRECONDITION",
        "ABORTED",
        "OUT_OF_RANGE",
        "UNIMPLEMENTED",
        "INTERNAL",
        "UNAVAILABLE",
        "DATA_LOSS",
        "UNAUTHENTICATED",
    ]
)
_COUNT = re.compile(r"[0-9]{1,16}(?:[.][0-9]{1,16})?(?:[eE][+-]?[0-9]{1,2})?")
MAX_BYTES = 8 * 1024 * 1024


def _require(condition):
    if not condition:
        raise ValueError("unsupported RPC metric export")


def _identity(metric):
    _require(type(metric) is dict and all(type(v) is str for v in metric.values()))
    labels = dict(metric)
    name = _METRIC.fullmatch(labels.pop("__name__", ""))
    _require(
        name and labels.get("k8s_namespace_name") == "boutique" and labels.get("rpc_system_name") == "grpc"
    )
    deployment = labels.get("k8s_deployment_name")
    _require(
        deployment in _DEPLOYMENTS
        and re.fullmatch(deployment + r"-[a-z0-9]+-[a-z0-9]+", labels.get("k8s_pod_name", ""))
    )
    _require(labels.get("rpc_method", "") in _METHODS)
    if name[2] == "count":
        _require("le" not in labels)
        part = "count"
    else:
        part = labels.pop("le", None)
        _require(part in _BUCKETS)
    return (name[1], tuple(sorted(labels.items()))), part


def _series(values, at):
    _require(type(values) is list and 1 <= len(values) <= 1024)
    samples = {}
    for row in values:
        _require(type(row) is list and len(row) == 2)
        t, value = row
        _require(type(t) in (Decimal, int) and at - 120 < t <= at)
        _require(type(t) is int or t.as_tuple().exponent >= -3)
        ms = int(t * 1000)
        _require(not samples or ms > next(reversed(samples)))
        _require(type(value) is str and _COUNT.fullmatch(value))
        v = Decimal(value)
        _require(v == v.to_integral_value() and 0 <= v < 2**53)
        samples[ms] = int(v)
    return samples


def _measure(parts, at):
    if set(parts) != {"count", *_BUCKETS}:
        return {"state": "missing"}
    stamps = list(parts["count"])
    if any(list(p) != stamps for p in parts.values()):
        return {"state": "misaligned"}
    if len(stamps) < 2:
        return {"state": "single"}
    previous = None
    for t in stamps:
        n, inf, low, high = (parts[k][t] for k in ("count", "+Inf", "0.1", "0.25"))
        if n != inf or not low <= high <= n:
            return {"state": "invalid_buckets"}
        # A cumulative bucket can increase even when a disjoint bin decreases.
        current = (low, high - low, n - high)
        if previous is not None and any(x < y for x, y in zip(current, previous, strict=True)):
            return {"state": "reset_or_conflict"}
        previous = current
    if any(b - a > 22_500 for a, b in pairwise(stamps)):
        return {"state": "gap"}

    def delta(key):
        return parts[key][stamps[-1]] - parts[key][stamps[0]]

    total = delta("count")
    return {
        "state": "observed" if total else "idle",
        "samples": len(stamps),
        "start_age_ms": 1000 * at - stamps[0],
        "end_age_ms": 1000 * at - stamps[-1],
        "calls": total,
        "at_least_180ms_min": total - delta("0.25"),
        "at_least_180ms_max": total - delta("0.1"),
    }


def inspect(payload: bytes, *, at: int):
    """Fixed-scope raw matrix only. Never echo arbitrary text, identities or labels."""
    _require(type(at) is int and 120 < at < 2**34 and type(payload) is bytes and len(payload) <= MAX_BYTES)
    try:
        data = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=holmes_io._unique,
            parse_float=Decimal,
            parse_constant=holmes_io._invalid_number,
        )
        _require(type(data) is dict and set(data) == {"status", "data"} and data["status"] == "success")
        result = data["data"]
        _require(
            type(result) is dict
            and set(result) == {"resultType", "result"}
            and result["resultType"] == "matrix"
        )
        series = result["result"]
        _require(type(series) is list and len(series) <= 4096)
        groups = {}
        for index, item in enumerate(series, 1):
            _require(type(item) is dict and set(item) == {"metric", "values"})
            ident, part = _identity(item["metric"])
            group = groups.setdefault(ident, {})
            _require(part not in group)
            group[part] = (index, _series(item["values"], at))
        rows = []
        for (side, labels), group in groups.items():
            labels = dict(labels)
            code = labels.get("rpc_response_status_code")
            status = "ok" if code == "OK" else "non_ok" if code in _CODES else "unresolved"
            rows.append(
                {
                    "side": side,
                    "deployment": labels["k8s_deployment_name"],
                    "method": _METHODS[labels.get("rpc_method", "")],
                    "status": status,
                    "sources": {p: group[p][0] for p in sorted(group)},
                    **_measure({p: v for p, (_, v) in group.items()}, at),
                }
            )
        return {"window_s": 120, "series": len(series), "rows": rows}
    except (ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        raise ValueError("unsupported RPC metric export") from None

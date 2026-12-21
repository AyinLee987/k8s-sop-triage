"""Read direct client calls in one pinned product request. Uses only the local Go fixture."""

from __future__ import annotations

import argparse
import json
from itertools import pairwise
from pathlib import Path

from . import recommendation_wait, upstream

_GET = "hipstershop.ProductCatalogService/GetProduct"
_LIST = "hipstershop.RecommendationService/ListRecommendations"
_ADS = "hipstershop.AdService/GetAds"
_PREFIX = [
    _GET,
    "hipstershop.CurrencyService/GetSupportedCurrencies",
    "hipstershop.CartService/GetCart",
    "hipstershop.CurrencyService/Convert",
    _LIST,
]


def _require(ok):
    if not ok:
        raise ValueError("invalid product span comparison")


def _ms(x):
    return type(x) is int and 0 <= x <= 3_600_000


def measure(total_ms, calls):
    """Only after the SDK reader has checked one HTTP parent and each direct edge.

    Reject ambiguous ordering. Detail counts are observations, not promises of
    coverage. A gap can include a lost span, uninstrumented work, or both.
    """
    _require(_ms(total_ms) and type(calls) is list and 6 <= len(calls) <= 11)
    for item in calls:
        _require(type(item) is dict and item.keys() == {"method", "start_ms", "end_ms", "code"})
        start, end, code = item["start_ms"], item["end_ms"], item["code"]
        _require(_ms(start) and _ms(end) and start < end <= total_ms)
        _require(type(code) is int and 0 <= code <= 16)
    ordered = sorted(calls, key=lambda r: r["start_ms"])
    _require(all(a["end_ms"] <= b["start_ms"] for a, b in pairwise(ordered)))
    details = ordered[len(_PREFIX) : -1]
    _require([s["method"] for s in ordered] == [*_PREFIX, *([_GET] * len(details)), _ADS])
    # In this route a failed recommendation or detail stops the loop.
    _require(not any(s["code"] for s in [*ordered[:-2], ordered[-1]]))

    def duration(row):
        return row["end_ms"] - row["start_ms"]

    # Keep the actual gaps. Equal amounts of uncovered time may occur at
    # completely different points (before the fifth detail vs after GetAds).
    previous = [0, *(row["end_ms"] for row in ordered)]
    following = [*(row["start_ms"] for row in ordered), total_ms]
    gaps = [[a, b] for a, b in zip(previous, following, strict=True) if a < b]
    listing = ordered[len(_PREFIX) - 1]
    return {
        "total_ms": total_ms,
        "primary_ms": duration(ordered[0]),
        "list_ms": duration(listing),
        "seen_detail_ms": [duration(x) for x in details],
        "other_rpc_ms": sum(duration(x) for x in [*ordered[1:4], ordered[-1]]),
        "uncovered_ms": total_ms - sum(map(duration, ordered)),
        "uncovered_ranges_ms": gaps,
        "seen_error": ("list" if listing["code"] else "detail") if ordered[-2]["code"] else None,
    }


def _without_last(row):
    before = sorted(row["calls"], key=lambda r: r["start_ms"])
    _require(len(before) == 11 and before[-2]["method"] == _GET)
    return before[:-2] + before[-1:]


def compare(rows):
    """Check the blind measurements against the independent schedule, then remove one span."""
    _require(type(rows) is list and len(rows) == 9)
    trials = {}
    observations = {}
    for row in rows:
        _require(
            type(row) is dict
            and row.keys() == {"case", "total_ms", "cards", "http", "response_bytes", "calls"}
        )
        name = row["case"]
        _require(type(name) is str and name not in trials)
        read = measure(row["total_ms"], row["calls"])
        _require(read == measure(row["total_ms"], row["calls"][::-1]))
        trials[name] = row
        observations[name] = read
    _require(
        set(trials)
        == {
            "control",
            "primary",
            "list",
            "details",
            "last",
            "before_last",
            "write",
            "last_error",
            "list_error",
        }
    )
    for name, row in trials.items():
        read = observations[name]
        failed = name.endswith("_error")
        _require(all(type(row[k]) is int for k in ("cards", "http", "response_bytes")))
        _require(row["http"] == 200 and row["cards"] == (0 if failed else 4) and row["response_bytes"] > 0)
        details = [] if name == "list_error" else [202 if name == "details" else 2] * 5
        if name in ("last", "last_error"):
            details[-1] += 1000
        _require(
            read
            == {
                "total_ms": (12 if name == "list_error" else 22) + (0 if name == "control" else 1000),
                "primary_ms": 1002 if name == "primary" else 2,
                "list_ms": 1002 if name in ("list", "list_error") else 2,
                "seen_detail_ms": details,
                "other_rpc_ms": 8,
                "uncovered_ms": 1000 if name in ("write", "before_last") else 0,
                "uncovered_ranges_ms": {"write": [[22, 1022]], "before_last": [[18, 1018]]}.get(name, []),
                "seen_error": ("list" if name == "list_error" else "detail") if failed else None,
            }
        )
        _require([x["code"] for x in row["calls"] if x["code"]] == ([14] if failed else []))
    # A stronger pair than HTTP 200 vs HTTP 200 alone. Same card count, byte count,
    # and timing of every remaining direct RPC, including the subsequent ad request.
    a, b, c = (trials[k] for k in ("last", "before_last", "last_error"))
    _require(a["response_bytes"] == b["response_bytes"] and a["response_bytes"] != c["response_bytes"])
    reduced = _without_last(a)
    _require(reduced == _without_last(b) == _without_last(c))
    partial = measure(a["total_ms"], reduced)
    _require(partial["uncovered_ms"] == 1002 and partial["seen_error"] is None)
    _require(partial["uncovered_ranges_ms"] == [[18, 1020]])
    return {
        "revision": upstream.REVISION,
        "clock": "testing/synctest",
        "observed_calls": sum(len(row["calls"]) for row in rows),
        "cases": {
            name: {**view, **{k: trials[name][k] for k in ("http", "cards", "response_bytes")}}
            for name, view in sorted(observations.items())
        },
        "without_fifth_detail": partial,
    }


def run(source: Path) -> dict:
    rows = recommendation_wait._run_overlay(
        source,
        "TestRecommendationTrace",
        (*recommendation_wait._OVERLAYS, "recommendation_trace_test.go"),
        "RECOMMENDATION_TRACE ",
    )
    return compare(rows)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(cli.parse_args().source), separators=(",", ":")))


if __name__ == "__main__":
    main()

"""Check which server observations distinguish otherwise identical GetQuote failures."""

from __future__ import annotations

import argparse
import json
from itertools import combinations
from pathlib import Path

from triage.cart_quote import identify
from triage.holmes_io import _same_json

from . import catalog_path, upstream

_TEST = "TestCartQuoteRoute"
_CASES = {
    "payment": ("paymentservice", 0, 0),
    "recommendation": ("recommendationservice", 0, 0),
    "interceptor": ("shippingservice", 1, 0),
    "handler": ("shippingservice", 1, 1),
    "ok": ("shippingservice", 1, 1),
}
_ERROR = (
    "failed to get shipping quote: rpc error: code = Unimplemented desc = "
    "unknown service hipstershop.ShippingService"
)
_METHODS = ("GetSupportedCurrencies", "GetCart", "ListRecommendations", "GetQuote", "Convert")
_SIGNALS = ("registered", "tap", "intercepted", "handled")


def _require(test):
    if not test:
        raise ValueError("unexpected route observation")


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        return catalog_path._read_result(proc, _TEST, "CART_ROUTE ")


def _separation(failed, signals=_SIGNALS):
    """Count distinguishable pairs, never weighting repeats as independent cases."""
    pairs = list(combinations(failed, 2))
    table = []
    shortest = []
    for width in range(len(signals) + 1):
        for fields in combinations(signals, width):
            distinct = sum(any(a[key] != b[key] for key in fields) for a, b in pairs)
            table.append({"fields": list(fields), "distinct_pairs": distinct})
            if distinct == len(pairs) and (not shortest or width == len(shortest[0])):
                shortest.append(list(fields))
    return {"pairs": len(pairs), "comparisons": table, "smallest_complete_sets": shortest}


def measure(rows):
    """Compare only a fixed set of controlled observations. Never export the raw error."""
    _require(isinstance(rows, list) and len(rows) == len(_CASES))
    results = {}
    for row, (name, (registered, intercepted, handled)) in zip(rows, _CASES.items(), strict=True):
        ok = name == "ok"
        methods = _METHODS if ok else _METHODS[:-1]
        expected = {
            "case": name,
            "registered": registered,
            "tap": 1,
            "intercepted": intercepted,
            "handled": handled,
            "http": 200 if ok else 500,
            "warning": False,
            "error": "" if ok else _ERROR,
            "rpcs": [
                {"method": m, "status": "Unimplemented" if not ok and m == "GetQuote" else "OK"}
                for m in methods
            ],
        }
        _require(_same_json(row, expected))
        observed = identify("GET", "/cart", row["http"], row["error"])
        _require(observed == (None if ok else {"rpc": "shippingservice.GetQuote", "code": "Unimplemented"}))
        results[name] = {
            "http": row["http"],
            "identified": observed,
            "calls": len(row["rpcs"]),
            **{key: row[key] for key in _SIGNALS},
        }

    failed = [row for row in rows if row["http"] == 500]
    # Fields actually visible to the client. Do not use trial labels or server counters.
    for row in failed[1:]:
        _require(all(_same_json(row[key], failed[0][key]) for key in ("http", "error", "warning", "rpcs")))
    return {
        "cases": results,
        "same_client_evidence": [row["case"] for row in failed],
        "natural_dispatch": ["payment", "recommendation"],
        "copied_description": ["interceptor", "handler"],
        "separation": _separation(failed),
    }


def run(source, repeats=1):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("invalid repeat count")
    rows = capture(source)
    report = measure(rows)
    for _ in range(repeats - 1):
        _require(_same_json(rows, capture(source)))
    return {"version": 1, "revision": upstream.REVISION, "synthetic": True, "repeats": repeats, **report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose an unused filename")
    try:
        report = run(args.source, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(report, allow_nan=False, indent=2) + "\n")
    except Exception:  # noqa: BLE001 - never print data or raw build diagnostics
        parser.exit(2, "Cannot verify the isolated quote routing experiment or save the report.\n")
    print(
        json.dumps(
            {"runs": args.repeats, "controls": len(report["cases"]), "pairs": report["separation"]["pairs"]}
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

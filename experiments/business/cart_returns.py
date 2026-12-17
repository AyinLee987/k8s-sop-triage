"""Check which return observations distinguish GetQuote failures after method entry."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from triage.holmes_io import _same_json

from . import cart_route, catalog_path, upstream

_TEST = "TestQuoteReturns"
_EXTRA = ("method_return", "dispatch_return", "inner_client")
_SIGNALS = cart_route._SIGNALS + _EXTRA
_UN = "Unimplemented"
_CASES = {
    "payment": ("paymentservice", 0, 0, "", "", _UN),
    "recommendation": ("recommendationservice", 0, 0, "", "", _UN),
    "interceptor": ("shippingservice", 1, 0, "", _UN, _UN),
    "handler": ("shippingservice", 1, 1, _UN, _UN, _UN),
    "after": ("shippingservice", 1, 1, "OK", _UN, _UN),
    "client": ("shippingservice", 1, 1, "OK", "OK", "OK"),
    "ok": ("shippingservice", 1, 1, "OK", "OK", "OK"),
}


def _require(ok):
    if not ok:
        raise ValueError("unverified quote return panel")


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        return catalog_path._read_result(proc, _TEST, "QUOTE_RETURNS ")


def _reference(row):
    # The control contract is only used to check the fixture. Never include
    # the trial name, configuration or intended peer among the observations.
    name = row["case"]
    peer, admitted, entered, method, dispatch, inner = _CASES[name]
    ok = name == "ok"
    return {
        "case": name,
        "registered": peer,
        "tap": 1,
        "intercepted": admitted,
        "handled": entered,
        "method_return": method,
        "dispatch_return": dispatch,
        "inner_client": inner,
        "http": 200 if ok else 500,
        "error": "" if ok else cart_route._ERROR,
        "warning": False,
        "rpcs": [
            {"method": m, "status": _UN if not ok and m == "GetQuote" else "OK"}
            for m in (cart_route._METHODS if ok else cart_route._METHODS[:-1])
        ],
    }


def measure(rows):
    _require(type(rows) is list and len(rows) == len(_CASES))
    observed = {}
    for row in rows:
        _require(type(row) is dict and type(row.get("case")) is str and row["case"] in _CASES)
        name = row["case"]
        _require(name not in observed and _same_json(row, _reference(row)))
        observed[name] = row
    # Verify that all original cases still have their original observations.
    original = [{k: v for k, v in observed[name].items() if k not in _EXTRA} for name in cart_route._CASES]
    baseline = cart_route.measure(original)
    _require(baseline["separation"]["smallest_complete_sets"] == [["registered", "handled"]])
    callers = [{k: r[k] for k in ("http", "error", "warning", "rpcs")} for r in rows if r["http"] == 500]
    _require(len(callers) == 6 and all(_same_json(r, callers[0]) for r in callers))
    panel = {name: {k: observed[name][k] for k in _SIGNALS} for name in _CASES}
    failed = [obs for name, obs in panel.items() if observed[name]["http"] == 500]
    table = cart_route._separation(failed, _SIGNALS)
    totals = {tuple(row["fields"]): row["distinct_pairs"] for row in table["comparisons"]}
    old = ("registered", "handled")
    summary = {
        "requests": len(rows),
        "identical_failures": len(failed),
        "pairs": table["pairs"],
        "caller_only": totals[()],
        "registry_and_entry": totals[old],
        "add_method": totals[(*old, "method_return")],
        "add_dispatch": totals[(*old, "dispatch_return")],
        "add_both": totals[(*old, "method_return", "dispatch_return")],
    }
    return {
        "summary": summary,
        "observations": panel,
        "original_pairs": baseline["separation"]["pairs"],
        "separation": table,
    }


def run(source, repeats):
    _require(type(repeats) is int and 1 <= repeats <= 20)
    report = measure(capture(source))
    for _ in range(1, repeats):
        _require(_same_json(measure(capture(source)), report))
    return {"version": 1, "synthetic": True, "revision": upstream.REVISION, "repeats": repeats, **report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        report = run(args.source, args.repeats)
        text = json.dumps(report, ensure_ascii=True, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(text)
    except Exception:  # noqa: BLE001 - keep raw fixture and build details private
        parser.exit(2, "Cannot verify the isolated return observations or write the report.\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()

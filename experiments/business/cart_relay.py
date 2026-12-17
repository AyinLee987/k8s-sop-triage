"""Challenge GetQuote endpoint observations with a real second in-memory gRPC hop."""

from __future__ import annotations

import argparse
import json
from itertools import combinations
from pathlib import Path

from triage import quote_receiver
from triage.holmes_io import _same_json

from . import cart_return_review, cart_route, catalog_path, upstream

_TEST = "TestQuoteRelay"
_M, _D, _I = "method_return", "dispatch_return", "inner_client"
_R = ("relay_inner", "relay_return")
_ORDER = (_M, _D, *_R, _I)
_UN = "Unimplemented"
_EXPECTED = {
    "handler": ((_UN, _UN, _UN, _UN, _UN), ["method_return"]),
    "after": (("OK", _UN, _UN, _UN, _UN), ["method_to_dispatch"]),
    "relay": (("OK", "OK", "OK", _UN, _UN), ["relay_return"]),
    "client": (("OK", "OK", "OK", "OK", "OK"), ["after_inner_client"]),
    "ok": (("OK", "OK", "OK", "OK", "OK"), []),
}


def _require(ok):
    if not ok:
        raise ValueError("unverified two-hop quote observation")


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        return catalog_path._read_result(proc, _TEST, "QUOTE_RELAY ")


def _contract(name):
    ok = name == "ok"
    methods = cart_route._METHODS if ok else cart_route._METHODS[:-1]
    return {
        "case": name,
        "tap": 1,
        "relay_tap": 1,
        "registered": "shippingservice",
        "intercepted": 1,
        "handled": 1,
        "warning": False,
        "http": 200 if ok else 500,
        "error": "" if ok else cart_route._ERROR,
        "rpcs": [{"method": m, "status": _UN if m == "GetQuote" and not ok else "OK"} for m in methods],
        **dict(zip(_ORDER, _EXPECTED[name][0], strict=True)),
    }


def _comparison(names, views, fields):
    keys = [tuple(v[k] for k in fields) for v in views]
    same = [(a, b) for a, b in combinations(range(len(keys)), 2) if keys[a] == keys[b]]
    return {
        "fields": list(fields),
        "distinct": len(keys) * (len(keys) - 1) // 2 - len(same),
        "indistinguishable": [sorted([names[a], names[b]]) for a, b in same],
    }


def measure(panel):
    _require(type(panel) is list and len(panel) == len(_EXPECTED))
    rows = {}
    for row in panel:
        _require(type(row) is dict and type(row.get("case")) is str)
        name = row["case"]
        _require(name in _EXPECTED and name not in rows and _same_json(row, _contract(name)))
        rows[name] = row
    views = {}
    decisions = {}
    for name in _EXPECTED:
        row = rows[name]
        # Linkage is checked at both servers in Go. The projection contains
        # only measured status, counts, registry and scope guarantees.
        view = cart_return_review.project(row, bound=True, single=True)
        coarse = quote_receiver.review(view)
        extended = {**view, **{k: row[k] for k in (*_R, "relay_tap")}}
        detailed = quote_receiver.review_relay(extended)
        _require(coarse is not None and detailed is not None)
        _require(detailed["events"] == _EXPECTED[name][1])
        _require(coarse["events"] == (["dispatch_to_client"] if name == "relay" else detailed["events"]))
        decisions[name] = {"endpoints": coarse["events"], "with_relay": detailed["events"]}
        views[name] = extended

    names = [name for name in _EXPECTED if views[name]["caller"] == _UN]
    failed = [views[name] for name in names]
    comparisons = {
        key: _comparison(names, failed, fields)
        for key, fields in (
            ("entry", ("registered", "intercepted", "handled")),
            ("method_dispatch", (_M, _D)),
            ("method_client", (_M, _I)),
            ("dispatch_client", (_D, _I)),
            ("three_returns", (_M, _D, _I)),
        )
    }
    separation = cart_route._separation(failed, _ORDER)
    masking = []
    for hidden in [(), (_R[0],), (_R[1],), _R]:
        notes = [quote_receiver.review_relay({**v, **dict.fromkeys(hidden)}) for v in failed]
        _require(all(n is not None for n in notes))
        masking.append(
            {
                "hidden": list(hidden),
                "inside_relay": sum("relay_return" in n["events"] for n in notes),
                "between_endpoints": sum("dispatch_to_client" in n["events"] for n in notes),
            }
        )
    return {
        "summary": {
            "requests": len(panel),
            "linked_arrivals": sum(v["tap"] + v["relay_tap"] for v in views.values()),
            "identical_failures": len(failed),
            "pairs": separation["pairs"],
            **{k: c["distinct"] for k, c in comparisons.items()},
        },
        "comparisons": comparisons,
        "smallest_complete_sets": separation["smallest_complete_sets"],
        "returns": {name: {k: v[k] for k in (*_ORDER, "caller")} for name, v in views.items()},
        "decisions": decisions,
        "relay_masks": masking,
    }


def run(source, repeats=1):
    _require(type(repeats) is int and 1 <= repeats <= 20)
    result = measure(capture(source))
    for _ in range(repeats - 1):
        _require(_same_json(result, measure(capture(source))))
    return {"version": 1, "synthetic": True, "revision": upstream.REVISION, "repeats": repeats, **result}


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
    except Exception:  # noqa: BLE001 - keep fixture and build details private
        parser.exit(2, "Cannot verify the isolated relay observations or write the report.\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()

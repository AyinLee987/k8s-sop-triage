"""Test GET /cart call-site identification against actual client RPCs in an isolated frontend."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from triage.cart_quote import identify
from triage.holmes_io import _same_json

from . import catalog_path, upstream

_TEST = "TestCartQuote"
_METHODS = ("GetSupportedCurrencies", "GetCart", "ListRecommendations", "GetQuote", "Convert")
_FAILED = {
    "ok": None,
    "recommendation_error": "ListRecommendations",
    "cart_error": "GetCart",
    "quote_error": "GetQuote",
    "convert_error": "Convert",
    "quote_echo": "GetQuote",
    "quote_early": "GetQuote",
    "quote_handler": "GetQuote",
}
_ENDPOINTS = {
    "GetCart": "cartservice.GetCart",
    "GetQuote": "shippingservice.GetQuote",
    "Convert": "currencyservice.Convert",
}


def _require(test):
    if not test:
        raise ValueError("inconsistent GET /cart controls")


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        return catalog_path._read_result(proc, _TEST, "CART_QUOTE ")


def measure(rows):
    """The classifier receives no RPC trace, case, warning or handler information."""
    _require(isinstance(rows, list) and len(rows) == len(_FAILED))
    checks = {}
    for row, (name, failed) in zip(rows, _FAILED.items(), strict=True):
        _require(isinstance(row, dict) and isinstance(row.get("error"), str))
        observed = identify("GET", "/cart", row.get("http"), row["error"])
        fatal = failed in _ENDPOINTS
        status = "Unimplemented" if name in ("quote_early", "quote_handler") else "Unavailable"
        last = _METHODS.index(failed) + 1 if fatal else len(_METHODS)
        expected = {
            "case": name,
            "http": 500 if fatal else 200,
            "warning": failed == "ListRecommendations",
            "error": row["error"] if fatal else "",
            "quote_handled": name not in ("cart_error", "quote_early"),
            "rpcs": [{"method": m, "status": status if m == failed else "OK"} for m in _METHODS[:last]],
        }
        _require(_same_json(row, expected))
        # Validate against the terminal client call, independently captured by
        # the interceptor. A warning need not be the reason for an HTTP error.
        last_rpc = row["rpcs"][-1]
        truth = (
            {"rpc": _ENDPOINTS[last_rpc["method"]], "code": last_rpc["status"]} if row["http"] == 500 else None
        )
        _require(observed == truth)
        checks[name] = {
            "http": row["http"],
            "warning": row["warning"],
            "calls": last,
            "identified": observed,
            "quote_handled": row["quote_handled"],
        }

    lookup = {r["case"]: r for r in rows}
    outer = "failed to get shipping quote: "
    inner = "failed to convert currency for shipping cost: "
    _require(
        all(lookup[name]["error"].startswith(outer) for name in ("quote_error", "convert_error", "quote_echo"))
    )
    _require(
        inner in lookup["quote_echo"]["error"].partition(" desc = ")[2]
        and inner in lookup["convert_error"]["error"].partition("rpc error: ")[0]
    )
    early, inside = lookup["quote_early"], lookup["quote_handler"]
    _require(all(early[k] == inside[k] for k in ("http", "warning", "error", "rpcs")))
    _require(early["quote_handled"] is False and inside["quote_handled"] is True)
    return checks


def run(source, repeats=1):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("invalid repeat count")
    rows = capture(source)
    cases = measure(rows)
    for _ in range(repeats - 1):
        _require(_same_json(rows, capture(source)))
    return {
        "version": 1,
        "revision": upstream.REVISION,
        "synthetic": True,
        "repeats": repeats,
        "cases": cases,
        "same_client_evidence": ["quote_early", "quote_handler"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose an unused filename")
    try:
        result = run(args.source, args.repeats)
        with args.out.open("x", encoding="utf-8", newline="\n") as dest:
            dest.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - no private build output or request data
        parser.exit(2, "Cannot verify the isolated GET /cart experiment or save results.\n")
    print(json.dumps({"runs": args.repeats, "controls": len(result["cases"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

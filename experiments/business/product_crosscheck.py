"""Compare dispatch decisions with and without a synthetic client's evidence."""

from __future__ import annotations

import argparse
import json
from base64 import b64decode
from pathlib import Path

from triage.product_crosscheck import ClientPage, crosscheck
from triage.product_spans import _group
from triage.product_spans import review as spans

from . import upstream
from .product_wire import _check, _exchange, compare
from .recommendation_wait import _run_overlay

_STAGES = {"list_rpc": "ListRecommendations", "detail_rpc": "GetProduct"}
_FAIL = "Unavailable"


def _alter(logs, mode):
    entries = [json.loads(line) for line in logs.splitlines()]
    warnings = [e for e in entries if e["severity"] == "warning"]
    _check(len(warnings) == 2 and len(entries) == 11)
    first, second = sorted(warnings, key=lambda e: len(e["error"]))
    _check(second["error"].endswith(": " + first["error"]))
    if mode == "swap":
        first["error"], second["error"] = second["error"], first["error"]
    elif mode == "strip":
        second["error"] = first["error"]
    elif mode == "omit":
        del second["error"]
    else:
        raise ValueError("unknown control")
    return b"\n".join(json.dumps(e, separators=(",", ":")).encode() for e in entries)


def _score(actual, truth):
    good = bad = deferred = false_alarm = 0
    for guess, expected in zip(actual, truth, strict=True):
        if expected is None:
            false_alarm += int(guess is not None)
        elif guess is None:
            deferred += 1
        elif guess == expected:
            good += 1
        else:
            bad += 1
    return {"right": good, "wrong": bad, "defer": deferred, "false_alarm": false_alarm}


def _report(pages, logs, batches, expected):
    # Material shown to each reader excludes injection, service and exporter records.
    keys = [p.parent for p in pages]
    by_trace = spans(batches, keys)
    checked = crosscheck(pages, logs, batches, expected_cards=4)
    _check(checked[::-1] == crosscheck(pages[::-1], logs, batches[::-1], expected_cards=4))
    truth = [expected[k] for k in keys]
    trace = []
    for r in by_trace:
        errors = r["seen_errors"]
        trace.append((errors[0]["method"], errors[0]["code"]) if len(errors) == 1 else None)
    log = [(_STAGES[r["log_stage"]], r["log_code"]) if r["log_stage"] in _STAGES else None for r in checked]
    strict = [l if r["check"] == "compatible" else None for l, r in zip(log, checked, strict=True)]
    action = [(r["handoff"], r["log_code"]) if r["handoff"] else None for r in checked]
    named = [(t[0], _FAIL) if t else None for t in truth]
    return {
        "logs": _score(log, named),
        "trace": _score(trace, truth),
        "require_both": _score(strict, named),
        "crosscheck": _score(action, named),
        "checks": [r["check"] for r in checked],
    }


def _material(data):
    browser = data["browser"]
    pages = [
        ClientPage(p["parent"], p["http"], b64decode(p["body"], validate=True), p["session"])
        for p in browser["pages"]
    ]
    logs = b64decode(browser["logs"], validate=True)
    # Scoring ONLY. Derive expected method and code from the independent RPC records.
    expected = {}
    for t in data["tickets"]:
        failed = [(r["method"].split("/")[1], r["code"]) for r in t["received"] if r["code"]]
        _check(len(failed) <= 1 and (not failed or failed[0][1] == 14))
        expected[t["parent"]] = failed[0] if failed else None
    keys = list(expected)
    _check([p.parent for p in pages] == keys[::-1])
    return pages, logs, expected


def exercise(data, *, partial):
    compare(data, partial=partial)
    pages, logs, expected = _material(data)
    keys = list(expected)
    batches = data["batches"]
    variants = {
        "as_observed": (logs, batches),
        "missing_detail_field": (_alter(logs, "omit"), batches),
        "stripped_detail_prefix": (_alter(logs, "strip"), batches),
    }
    if not partial:
        variants.update(
            exchanged_http=(logs, _exchange(batches, keys)), exchanged_errors=(_alter(logs, "swap"), batches)
        )
    result = {name: _report(pages, log, trace, expected) for name, (log, trace) in variants.items()}
    _check(result["as_observed"]["logs"]["right"] == 2)
    _check(result["as_observed"]["trace"]["right"] == 2 - int(partial))
    _check(
        all(
            not r[key]["false_alarm"]
            for r in result.values()
            for key in ("trace", "logs", "require_both", "crosscheck")
        )
    )
    _check(result["as_observed"]["require_both"]["right"] == 2 - int(partial))
    _check(result["as_observed"]["crosscheck"]["right"] == 2)
    _check(result["missing_detail_field"]["crosscheck"]["defer"] == 1)
    _check(result["stripped_detail_prefix"]["logs"]["wrong"] == 1)
    _check(result["stripped_detail_prefix"]["crosscheck"]["defer"] == 1)
    if not partial:
        _check(result["exchanged_http"]["trace"]["wrong"] == 2)
        _check(result["exchanged_errors"]["logs"]["wrong"] == 2)
        _check(all(result[k]["crosscheck"]["defer"] == 2 for k in ("exchanged_http", "exchanged_errors")))
    _check(all(r["crosscheck"]["wrong"] == 0 for r in result.values()))
    return result


def first_item(data):
    """Keep the same call types and statuses for both causes after masking."""
    pages, logs, expected = _material(data)
    keys = list(expected)
    _check(data["offered"] == 27 and data["rejected"] == data["sdk_errors"] == 0)
    _check(data["flushed"] and data["stopped"] and sum(map(len, data["batches"])) == 27)
    audited = spans(data["batches"], keys, receipts=data["tickets"])
    _check([r["receipt"] for r in audited] == ["matched"] * 3)
    _check([r["observed"] for r in audited] == [11, 6, 7])
    _check(audited[-1]["confirmed_detail_attempt"] == 1)
    _check(list(expected.values()) == [None, ("ListRecommendations", 14), ("GetProduct", 14)])

    def without(*indices):
        hide = {data["tickets"][i]["received"][j]["id"] for i, j in indices}
        return [[s for s in b if s["id"] not in hide] for b in data["batches"]]

    one = without((2, 5))
    both = without((1, 4), (2, 4), (2, 5))
    stripped = _alter(logs, "strip")
    groups = _group(both, keys)

    def visible(group):
        page, calls = group
        return page["bytes"], page["code"], sorted((s["method"], s["code"]) for s in calls)

    _check(visible(groups[1]) == visible(groups[2]))
    check = crosscheck(pages, stripped, both, expected_cards=4)
    _check(
        all(
            r["log_stage"] == "list_rpc"
            and r["log_code"] == _FAIL
            and r["page"] == "violation"
            and r["check"] == "error_not_seen"
            for r in check[:2]
        )
    )
    out = {
        "complete": _report(pages, logs, data["batches"], expected),
        "only_detail_failure_hidden": _report(pages, logs, one, expected),
        "ambiguous": _report(pages, stripped, both, expected),
    }
    _check(out["complete"]["crosscheck"]["right"] == 2)
    _check(out["only_detail_failure_hidden"]["crosscheck"]["right"] == 2)
    _check(out["ambiguous"]["logs"]["wrong"] == out["ambiguous"]["logs"]["right"] == 1)
    _check(out["ambiguous"]["crosscheck"]["defer"] == 2)
    _check(all(not r["crosscheck"]["false_alarm"] for r in out.values()))
    return out


def run(source: Path):
    out = {"revision": upstream.REVISION}
    for suffix, label in (("", "complete"), ("Loss", "partial"), ("First", "first_item")):
        cap = _run_overlay(
            source,
            "TestProductCrossCheck" + suffix,
            ("product_route_test.go", "product_wire_test.go"),
            "PRODUCT_WIRE ",
            collector=True,
            capture_pages=True,
        )
        out[label] = first_item(cap) if suffix == "First" else exercise(cap, partial=suffix == "Loss")
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", required=True, type=Path, help="pinned Boutique checkout or its src directory"
    )
    print(json.dumps(run(parser.parse_args().source), separators=(",", ":")))


if __name__ == "__main__":
    main()

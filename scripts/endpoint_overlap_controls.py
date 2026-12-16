"""Check ready EndpointSlice overlaps using only fixed synthetic objects and two literal jq programs."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from triage import endpoint_overlap, holmes_io

_VERSION = "discovery.k8s.io/v1"
_SCOPE = {"namespace": "boutique", "field_selector": None, "label_selector": None}
_SERVICE = "kubernetes.io/service-name"
_OTHER = "example.org/service-name"
_DIRECT = (
    '.items[] | {svc: .metadata.labels["kubernetes.io/service-name"], '
    "endpoints: [.endpoints[]? | {addr: .addresses, ready: .conditions.ready, target: .targetRef.name}]}"
)
_OTHER_LABEL = _DIRECT.replace(_SERVICE, _OTHER)
_A = ("paymentservice-58c6679c9f-abcde", "192.0.2.10", True)
_B = ("paymentservice-58c6679c9f-fghjk", "192.0.2.11", True)
_FRONT = ("frontend-7dd99dfc79-mnpqr", "192.0.2.12", True)
_PAYMENT_SHIPPING = (["paymentservice", "shippingservice"], False, 2)


def _require(ok):
    if not ok:
        raise ValueError("unexpected endpoint overlap control")


def _slice(suffix, service, members, *, other=None, family="IPv4"):
    labels = {_SERVICE: service}
    if other:
        labels[_OTHER] = other
    return {
        "apiVersion": _VERSION,
        "kind": "EndpointSlice",
        "metadata": {"namespace": "boutique", "name": service + "-" + suffix, "labels": labels},
        "addressType": family,
        "endpoints": [
            {
                "targetRef": {"kind": "Pod", "namespace": "boutique", "name": name},
                "addresses": [address],
                "conditions": {"ready": ready},
            }
            for name, address, ready in members
        ],
    }


def _cases():
    # Keep the two name and address sets identical even when their associations change.
    payment = _slice("aaaaa", "paymentservice", [_A, _B])
    shipping = _slice("bbbbb", "shippingservice", [_A, _B])
    shared = [payment, shipping]
    yield "shared", _DIRECT, shared, [_PAYMENT_SHIPPING]
    crossed = [(_A[0], _B[1], True), (_B[0], _A[1], True)]
    yield "crossed_addresses", _DIRECT, [payment, _slice("bbbbb", "shippingservice", crossed)], []
    readiness = [
        _slice("aaaaa", "paymentservice", [_A, (_B[0], _B[1], False)]),
        _slice("bbbbb", "shippingservice", [(_A[0], _A[1], False), _B]),
    ]
    yield "opposite_readiness", _DIRECT, readiness, []
    aliases = [_slice("ccccc", "frontend", [_FRONT]), _slice("ddddd", "frontend-external", [_FRONT])]
    yield "frontend_alias", _DIRECT, aliases, [(["frontend", "frontend-external"], True, 1)]
    # Extra slices repeat one address and add an IPv6 address for the same target.
    v6 = (_A[0], "2001:db8::10", True)
    repeats = [
        _slice("eeeee", "paymentservice", [_A]),
        _slice("fffff", "shippingservice", [_A]),
        _slice("ggggg", "paymentservice", [v6], family="IPv6"),
        _slice("hhhhh", "shippingservice", [v6], family="IPv6"),
    ]
    yield "repeated_slices", _DIRECT, shared + repeats, [_PAYMENT_SHIPPING]
    # Two slices of one Service. A different label yields exactly the same rows as "shared".
    forged = [
        _slice("aaaaa", "paymentservice", [_A, _B], other="paymentservice"),
        _slice("bbbbb", "paymentservice", [_A, _B], other="shippingservice"),
    ]
    yield "other_label", _OTHER_LABEL, forged, None


def _project(item, label):
    return {
        "svc": item["metadata"]["labels"][label],
        "endpoints": [
            {"addr": e["addresses"], "ready": e["conditions"]["ready"], "target": e["targetRef"]["name"]}
            for e in item["endpoints"]
        ],
    }


def _check(run, expression, items, expected, wrapped):
    _require(expression in (_DIRECT, _OTHER_LABEL))
    program = "[" + expression + "]" if wrapped else expression
    payload = {"apiVersion": _VERSION, "kind": "EndpointSliceList", "items": items}
    process = run(program, (json.dumps(payload) + "\n").encode("ascii"))
    _require(process.returncode == 0 and process.stderr == b"")
    rows = [holmes_io.parse_json(line) for line in process.stdout.splitlines()]
    projected = [_project(item, _SERVICE if expression == _DIRECT else _OTHER) for item in items]
    _require(holmes_io._same_json(rows, [projected] if wrapped else projected))
    params = {**_SCOPE, "kind": "endpointslices", "jq_expr": program}
    data = {
        "scope": {**_SCOPE, "resource": "endpointslices", "api_version": _VERSION},
        "matches_found": len(rows),
        "total_items_processed": len(items),
        "results": rows,
        "notes": [],
        "stderr": None,
    }
    view = endpoint_overlap.summarize(params, data)
    if expected is None:
        _require(view is None)
        pairs = []
    else:
        _require(isinstance(view, dict) and isinstance(view.get("pairs"), list))
        pairs = view["pairs"]
        _require(all(isinstance(pair, dict) for pair in pairs))
        keys = ("services", "expected_same_app", "shared_targets")
        actual = [[pair.get(key) for key in keys] for pair in pairs]
        _require(holmes_io._same_json(actual, [list(pair) for pair in expected]))
    return {
        "runs": 1,
        "verified": int(view is not None),
        "abstained": int(view is None),
        "pairs": len(pairs),
        "expected_same_app": sum(pair["expected_same_app"] for pair in pairs),
        "shared_targets": sum(pair["shared_targets"] for pair in pairs),
    }


def experiment(run):
    totals, results = Counter(), {}
    for label, expression, items, expected in _cases():
        counts = Counter()
        for order in (items, items[::-1]):
            for wrapped in (False, True):
                counts.update(_check(run, expression, order, expected, wrapped))
        results[label] = dict(counts)
        totals.update(counts)
    return {
        "version": 1,
        "cases": len(results),
        "orders": 2,
        "forms": 2,
        "counts": dict(totals),
        "by_case": results,
    }


def reproduce(path):
    with controls._verified_jq(path) as run:
        return experiment(run)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--jq", required=True, type=Path)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        report = reproduce(args.jq)
        text = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(text)
    except Exception:  # noqa: BLE001 - keep executable and fixture diagnostics private
        cli.exit(2, "Cannot verify the endpoint overlap controls or write the report.\n")
    print(json.dumps(report["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

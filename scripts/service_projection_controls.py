"""Check fixed Service projections on synthetic core/v1 objects, with counts-only output."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from triage import holmes_io, service_projection

_SCOPE = {"namespace": "boutique", "field_selector": None, "label_selector": None}
_DIRECT = ".items[] | {name: .metadata.name, selector: .spec.selector, ports: .spec.ports}"
# Deliberately forge the swapped projection on unchanged input. The resulting
# rows alone cannot distinguish this program from a genuine selector swap.
_FORCED = (
    ".items[] | {name: .metadata.name, selector: "
    '(if .metadata.name == "shippingservice" then {app: "paymentservice"} '
    'elif .metadata.name == "paymentservice" then {app: "shippingservice"} '
    "else .spec.selector end), ports: .spec.ports}"
)
_BASE = {
    "shippingservice": "shippingservice",
    "paymentservice": "paymentservice",
    "frontend-external": "frontend",
}
_SWAP = {**_BASE, "shippingservice": "paymentservice", "paymentservice": "shippingservice"}


def _require(ok):
    if not ok:
        raise ValueError("unexpected Service projection")


def _items(selectors, port_only=False):
    items = []
    for name, app in selectors.items():
        port_name, port, target = ("http", 80, 8080) if name == "frontend-external" else ("grpc", 50051, 50051)
        if port_only and name == "shippingservice":
            target = 50052
        items.append(
            {
                "kind": "Service",
                "apiVersion": "v1",
                "metadata": {"name": name, "namespace": "boutique", "labels": {"app": _BASE[name]}},
                "spec": {
                    "selector": {"app": app},
                    "ports": [{"name": port_name, "protocol": "TCP", "port": port, "targetPort": target}],
                },
            }
        )
    return items


def _cases():
    yield "aligned", _DIRECT, _items(_BASE), _BASE
    yield "swapped", _DIRECT, _items(_SWAP), _SWAP
    yield "port_only", _DIRECT, _items(_BASE, port_only=True), _BASE
    yield "forced_selector", _FORCED, _items(_BASE), _SWAP


def _expected(label, selectors):
    if label == "forced_selector":
        return None
    # Independent of the reviewer's manifest and comparison helpers.
    return {
        "items": [
            {
                "service": name,
                "expected_app": _BASE[name],
                "selected_app": selectors[name],
                "changed": selectors[name] != _BASE[name],
                "ports": "different" if label == "port_only" and name == "shippingservice" else "matches",
            }
            for name in sorted(_BASE)
        ]
    }


def _check(run, label, expression, items, selectors, wrapped):
    # Only the two literal programs above and their fixed array forms run.
    code = "[" + expression + "]" if wrapped else expression
    payload = {"kind": "ServiceList", "apiVersion": "v1", "items": items}
    process = run(code, (json.dumps(payload) + "\n").encode("ascii"))
    _require(process.returncode == 0 and process.stderr == b"")
    rows = [holmes_io.parse_json(line) for line in process.stdout.splitlines()]
    projected = []
    for item in items:
        name = item["metadata"]["name"]
        projected.append({"name": name, "selector": {"app": selectors[name]}, "ports": item["spec"]["ports"]})
    _require(holmes_io._same_json(rows, [projected] if wrapped else projected))
    params = {**_SCOPE, "kind": "services", "jq_expr": code}
    data = {
        "scope": {**_SCOPE, "resource": "services", "api_version": "v1"},
        "matches_found": len(rows),
        "total_items_processed": len(items),
        "results": rows,
        "notes": [],
        "stderr": None,
    }
    view = service_projection.summarize(params, data)
    _require(holmes_io._same_json(view, _expected(label, selectors)))
    verified = view["items"] if view is not None else []
    return {
        "runs": 1,
        "verified": int(view is not None),
        "abstained": int(view is None),
        "services": len(verified),
        "selector_changed": sum(row["changed"] for row in verified),
        "port_changed": sum(row["ports"] == "different" for row in verified),
    }


def experiment(run):
    totals, results = Counter(), {}
    for label, expression, items, selectors in _cases():
        counts = Counter()
        for order in (items, items[::-1]):
            for wrapped in (False, True):
                counts.update(_check(run, label, expression, order, selectors, wrapped))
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
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--jq", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        report = reproduce(args.jq)
        text = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            output.write(text)
    except Exception:  # noqa: BLE001 - keep raw diagnostics and fixture details out of reports
        cli.exit(2, "Cannot verify the Service controls or write the report.\n")
    print(json.dumps(report["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

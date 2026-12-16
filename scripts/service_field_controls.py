"""Fixed synthetic jq contrasts for supplemental Service field projections."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from scripts import service_projection_controls as base
from triage import holmes_io, service_field_review

# Only fixed programs and their array wrappers run. Each alternative below
# has to reproduce the exact bytes of the direct projection in its family.
_NAME = ".items[] | {name:.metadata.name,"
_PAIR = _NAME + "selector:.spec.selector,"
_PORTS = "ports:[.spec.ports[]|{port,targetPort,protocol}],"
_MANAGED = (
    _PAIR + "resourceVersion:.metadata.resourceVersion,"
    "managedFields:[.metadata.managedFields[]?|{manager,operation,time,fieldsV1:"
)
_PROGRAMS = {
    "aliases": {
        "direct": _NAME + "sel:.spec.selector,ports:[.spec.ports[]?|{port,target:.targetPort}]}",
        "labels": _NAME + "sel:.metadata.labels,ports:[.spec.ports[]?|{port,target:.targetPort}]}",
        "swapped": _NAME + "sel:.spec.selector,ports:[.spec.ports[]?|{port:.targetPort,target:.port}]}",
    },
    "whole": {
        "direct": _PAIR + "port:.spec.ports}",
        "swapped": _PAIR + "port:(.spec.ports|map({name,protocol,port:.targetPort,targetPort:.port}))}",
    },
    "unused": {
        "direct": _PAIR + _PORTS + "type:.type}",
        "other_null": _PAIR + _PORTS + "type:.status.type}",
    },
    "management": {
        "direct": _MANAGED + "(.fieldsV1|keys)}]}",
        "filtered": _MANAGED + '(.fieldsV1|keys|map(select(.=="f:spec")))}]}',
    },
}
_REASONS = {
    "aliases": ["selector_alias", "target_alias"],
    "whole": ["ports_alias"],
    "unused": ["null_type"],
    "management": ["management_metadata"],
}


def _items(variant):
    # Two selector differences, one distinct target port and a public alias
    # whose Service port is different from its target even in the manifest.
    items = base._items(base._SWAP, port_only=True)
    for index, item in enumerate(items, 1):
        meta, spec = item["metadata"], item["spec"]
        spec["type"] = "ClusterIP"
        managed = {"f:spec": {"f:selector": {}}}
        meta.update(
            resourceVersion=str(100 + index),
            managedFields=[
                {
                    "manager": "synthetic-owner",
                    "operation": "Update",
                    "apiVersion": "v1",
                    "time": "2025-01-01T00:00:00Z",
                    "fieldsType": "FieldsV1",
                    "fieldsV1": managed,
                }
            ],
        )
        if variant == "labels":
            meta["labels"], spec["selector"] = spec["selector"], meta["labels"]
        elif variant == "swapped":
            port = spec["ports"][0]
            port["port"], port["targetPort"] = port["targetPort"], port["port"]
        elif variant == "filtered":
            managed["f:metadata"] = {"f:labels": {}}
    return items


def _expected_row(case, item):
    meta, spec = item["metadata"], item["spec"]
    port = spec["ports"][0]
    row = {"name": meta["name"], "selector": spec["selector"]}
    if case == "aliases":
        row["sel"] = row.pop("selector")
        row["ports"] = [{"port": port["port"], "target": port["targetPort"]}]
    elif case == "whole":
        row["port"] = spec["ports"]
    elif case == "unused":
        row["ports"] = [{k: port[k] for k in ("port", "targetPort", "protocol")}]
        row["type"] = None
    else:
        entry = meta["managedFields"][0]
        row["resourceVersion"] = meta["resourceVersion"]
        owner = {k: entry[k] for k in ("manager", "operation", "time")}
        row["managedFields"] = [{**owner, "fieldsV1": ["f:spec"]}]
    return row


def _expected_view(case):
    expected = base._expected("port_only", base._SWAP)
    for item in expected["items"]:
        if case == "management":
            item["ports"] = "not_projected"
        elif case != "whole" and item["ports"] == "matches":
            item["ports"] = "partial"
    return expected


def _check(case, variant, code, rows, size):
    params = {**base._SCOPE, "kind": "services", "jq_expr": code}
    data = {
        "scope": {**base._SCOPE, "resource": "services", "api_version": "v1"},
        "matches_found": len(rows),
        "total_items_processed": size,
        "results": rows,
        "notes": [],
        "stderr": None,
    }
    state, view, reasons = service_field_review.assess(params, data)
    base._require(state == ("missing_pair" if case == "aliases" else "unsupported"))
    if variant != "direct":
        base._require(view is None and reasons == [])
        return Counter(runs=1, abstained=1, identical_controls=1)
    base._require(reasons == _REASONS[case] and holmes_io._same_json(view, _expected_view(case)))
    items = view["items"]
    counts = Counter(
        runs=1, verified=1, services=len(items), selector_changed=sum(i["changed"] for i in items)
    )
    counts.update("ports_" + item["ports"] for item in items)
    return counts


def experiment(run):
    totals, results = Counter(), {}
    for case, programs in _PROGRAMS.items():
        counts = Counter()
        for stride in (1, -1):
            expected = [_expected_row(case, item) for item in _items("direct")[::stride]]
            for wrapped in (False, True):
                direct = None
                for variant, literal in programs.items():
                    code = "[" + literal + "]" if wrapped else literal
                    items = _items(variant)[::stride]
                    payload = {"apiVersion": "v1", "kind": "ServiceList", "items": items}
                    process = run(code, (json.dumps(payload) + "\n").encode("ascii"))
                    base._require(process.returncode == 0 and process.stderr == b"")
                    rows = [holmes_io.parse_json(line) for line in process.stdout.splitlines()]
                    base._require(holmes_io._same_json(rows, [expected] if wrapped else expected))
                    if variant == "direct":
                        direct = process.stdout
                    else:
                        base._require(process.stdout == direct)
                    counts.update(_check(case, variant, code, rows, len(items)))
        results[case] = dict(counts)
        totals.update(counts)
    return {
        "version": 1,
        "synthetic": True,
        "jq_version": controls._VERSION,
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
    cli.add_argument("--jq", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        result = reproduce(args.jq)
        text = json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            output.write(text)
    except Exception:  # noqa: BLE001 - avoid disclosing fixture or process diagnostics
        cli.exit(2, "Cannot verify the pinned jq, synthetic Service fields or output file.\n")
    print(json.dumps(result["counts"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Verify fixed EndpointSlice projections against canned API pages in the pinned Holmes jq tool."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from scripts import paged_query_controls as paged
from scripts import query_argument_controls as queries
from scripts import table_selector_controls as table
from triage import drift_first_notice, holmes_io, query_review, slice_pair
from triage.redecision import require

_URL = "/apis/discovery.k8s.io/v1/namespaces/boutique/endpointslices?limit=500"
_KEY = "kubernetes.io/service-name"
_SCOPE = {"kind": "endpointslices", "namespace": "boutique", "field_selector": None, "label_selector": None}
# These programs are fixed independently of all projected or recorded requests.
_PROGRAMS = {
    "labels": '.items[] | {name: .metadata.name, service: .metadata.labels["kubernetes.io/service-name"]}',
    "addresses": ".items[] | {name: .metadata.name, addresses: [.endpoints[]?.addresses[]?]}",
    "first": '.items[] | {name: .metadata.name, service: .metadata.labels["kubernetes.io/service-name"], addresses: ([.endpoints[]?.addresses[]?] | .[:1])}',
    "joint": '.items[] | {name: .metadata.name, service: .metadata.labels["kubernetes.io/service-name"], addresses: [.endpoints[]?.addresses[]?]}',
}


def _slice(name, service, *addresses):
    return {
        "apiVersion": "discovery.k8s.io/v1",
        "kind": "EndpointSlice",
        "metadata": {"name": name, "namespace": "boutique", "labels": {_KEY: service, "app": "decoy"}},
        "addressType": "IPv4",
        "endpoints": [{"addresses": [address]} for address in addresses],
        "ports": [{"name": "web", "port": 8080, "protocol": "TCP"}],
    }


def _fixtures():
    base = [
        _slice("edge-a", "cart", "192.0.2.10", "192.0.2.11"),
        _slice("edge-b", "ship", "192.0.2.20"),
        _slice("edge-c", "cart", "192.0.2.30"),
    ]
    swapped = deepcopy(base)
    swapped[0]["metadata"]["labels"][_KEY] = "ship"
    swapped[1]["metadata"]["labels"][_KEY] = "cart"
    tail = deepcopy(base)
    tail[0]["endpoints"][1]["addresses"] = ["192.0.2.12"]
    empty = deepcopy(base)
    empty[1]["endpoints"] = []
    missing = deepcopy(base)
    del missing[0]["metadata"]["labels"][_KEY]
    overlap = deepcopy(base)
    overlap[2]["endpoints"][0]["addresses"] = ["192.0.2.10"]
    return {
        "base": base,
        "swap": swapped,
        "tail": tail,
        "empty": empty,
        "missing": missing,
        "overlap": overlap,
    }


def expected(items):
    """Read the source objects directly. Preserve missing labels, order and repeated addresses."""
    result = {}
    for item in items:
        meta = item["metadata"]
        name = meta["name"]
        require(name not in result and meta["namespace"] == "boutique")
        result[name] = {
            "service": meta["labels"].get(_KEY),
            "addresses": [ip for endpoint in item["endpoints"] for ip in endpoint["addresses"]],
        }
    return result


def _rows(data, fields):
    result = {}
    for row in data["results"]:
        require(set(row) == {"name", *fields} and row["name"] not in result)
        result[row["name"]] = {k: row[k] for k in fields}
    return result


def _join(services, addresses):
    require(services.keys() == addresses.keys())
    return {name: {**spec, **addresses[name]} for name, spec in services.items()}


def _read(folder, template, mode, pages, totals):
    params = {**_SCOPE, "jq_expr": _PROGRAMS[mode]}
    raw = paged.reply(folder, template, params, _URL, pages)
    data = holmes_io.parse_object(raw)
    require(data["scope"]["api_version"] == "discovery.k8s.io/v1")
    require(query_review._classify("jq", params, data) == "nonempty")
    fields = {"labels": ["service"], "addresses": ["addresses"]}.get(mode, ["service", "addresses"])
    batch = "split" if mode in ("labels", "addresses") else mode
    totals[batch + "_calls"] += 1
    totals[batch + "_pages"] += len(pages)
    totals[batch + "_bytes"] += len(raw.encode("utf8"))
    return _rows(data, fields)


def _cross_version(folder, template, items, totals):
    # Same slice names, both association and address change during a rollout.
    later = deepcopy(items["swap"])
    later[0]["endpoints"][0]["addresses"] = ["192.0.2.13"]
    later[1]["endpoints"][0]["addresses"] = ["192.0.2.21"]
    old, new = expected(items["base"]), expected(later)
    for first, second in ((items["base"], later), (later, items["base"])):
        services = _read(folder, template, "labels", [first], totals)
        addresses = _read(folder, template, "addresses", [second[::-1]], totals)
        mixed = _join(services, addresses)
        totals["separate_lists"] += 1
        totals["pairs"] += len(mixed)
        totals["seen_in_neither"] += sum(mixed[name] not in (old[name], new[name]) for name in mixed)
        together = _read(folder, template, "joint", [second], totals)
        require(together == expected(second))
        totals["joint_pairs"] += len(together)
        totals["joint_seen_in_neither"] += sum(
            together[name] not in (old[name], new[name]) for name in together
        )


def example():
    """Cross-check the private preview against a fixed program. Never execute a recorded expression."""
    path = Path(__file__).resolve().parents[1] / "examples" / "drift-first.json"
    original = holmes_io.parse_object(path.read_bytes())
    h = original["messages"][:-1]
    compacted = original["compacted"]
    first = drift_first_notice.review(h[:2], compacted=compacted)
    require(first["state"] == "first" and first["items"] == [{"issued": 2, "kind": "metadata_path"}])
    require(slice_pair.preview(h[:-1], compacted=compacted).params is None)
    require(drift_first_notice.review(h, compacted=compacted) == {**first, "state": "prior"})
    offer = slice_pair.preview(h, compacted=compacted)
    require(offer.state == "confirm_pair" and (offer.address_issued, offer.label_issued) == (1, 2))
    require(holmes_io._same_json(offer.params, {**_SCOPE, "jq_expr": _PROGRAMS["joint"]}))
    return {"draft": first, "after_both": offer.summary()}


def reproduce(source, jq):
    example()
    template = queries._templates(source)["jq"]
    items = _fixtures()
    static, rollout = Counter(), Counter()
    with table._sandbox(jq, query_tools=True) as folder:
        for objects in items.values():
            truth = expected(objects)
            for pages in ([objects], [objects[2:], objects[1::-1]]):
                rows = {k: _read(folder, template, k, pages, static) for k in _PROGRAMS}
                joined = _join(rows["labels"], rows["addresses"])
                require(joined == truth == rows["joint"])
                require(
                    rows["first"] == {n: {**v, "addresses": v["addresses"][:1]} for n, v in truth.items()}
                )
                static["scenarios"] += 1
                static["rows"] += len(truth)
                static["first_wrong_rows"] += sum(rows["first"][n] != truth[n] for n in truth)
                static["first_incomplete"] += int(rows["first"] != truth)
        _cross_version(folder, template, items, rollout)
        params = {**_SCOPE, "jq_expr": _PROGRAMS["joint"]}
        raw, reads = paged._capture(
            folder, template, params, _URL, [items["base"][:1], items["base"][1:]], fail_second=True
        )
        bad = holmes_io.parse_object(raw)
        require(reads == 2 and bad["stderr"] and not bad["results"])
    return {"fixed": dict(static), "between_lists": dict(rollout), "second_page_rejected": 1}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--example", action="store_true")
    cli.add_argument("--source", type=Path)
    cli.add_argument("--jq", type=Path)
    args = cli.parse_args()
    if args.example and not (args.source or args.jq):
        result = example()
    elif args.source and args.jq and not args.example:
        result = reproduce(args.source, args.jq)
    else:
        cli.error("choose --example or supply both --source and --jq")
    print(json.dumps(result, sort_keys=True))

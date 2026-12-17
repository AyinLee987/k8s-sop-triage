"""Compare flat ready aliases and per-member evidence with a pinned jq on synthetic slices."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from itertools import product
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from triage import endpoint_evidence, holmes_io

_QUERIES = {
    "error": ".items[]|{ready:[.endpoints[]?.addresses[]?.ip]}",
    "flat": ".items[]|{ready:[.endpoints[]?.addresses[]?]}",
    "separate": ".items[]|{ready:[.endpoints[]?.addresses[]?],flags:[.endpoints[]?.conditions.ready]}",
    "members": ".items[]|{members:[.endpoints[]?|{a:.addresses,r:.conditions.ready}]}",
}
_SCOPE = {"namespace": "boutique", "label_selector": None, "field_selector": None}
_FLAGS = (True, False, None, "missing")
_PARTS = ("addresses_ready", "addresses_not_ready", "addresses_unknown", "addresses_unlinked")


def _require(ok):
    if not ok:
        raise ValueError("unexpected synthetic readiness evidence")


def _fixture(flags, split, reverse):
    doc, _, _ = controls._fixtures()
    if reverse:
        doc["items"].reverse()
    expected = {"flat": [], "separate": [], "members": []}
    for item in doc["items"]:
        first, second = item["endpoints"]
        addresses = [
            *first["addresses"],
            *second["addresses"],
            "192.0.2.3" if item["addressType"] == "IPv4" else "2001:db8::3",
        ]
        members = []
        for endpoint, flag, group in zip(
            (first, second), flags, (addresses[:split], addresses[split:]), strict=True
        ):
            endpoint["addresses"] = group
            endpoint["conditions"] = {} if flag == "missing" else {"ready": flag}
            members.append({"a": group, "r": None if flag == "missing" else flag})
        expected["flat"].append({"ready": addresses})
        expected["separate"].append({"ready": addresses, "flags": [m["r"] for m in members]})
        expected["members"].append({"members": members})
    return (json.dumps(doc) + "\n").encode("ascii"), expected


def _score(expr, rows):
    params = {"kind": "endpointslices", "jq_expr": expr, **_SCOPE}
    body = {
        "scope": {**_SCOPE, "resource": params["kind"], "api_version": "discovery.k8s.io/v1"},
        "matches_found": 2,
        "total_items_processed": 2,
        "results": rows,
        "stderr": None,
        "notes": [],
    }
    result = endpoint_evidence.summarize(params, body, address_states=True)
    _require(result and result["address_entries"] == sum(result[k] for k in _PARTS) == 6)
    return result


def _run(run, flags, split, reverse, counts):
    inputs, expected = _fixture(flags, split, reverse)
    observed = {}
    counts["fixtures"] += 1
    for name, expr in _QUERIES.items():
        proc = run(expr, inputs)
        counts["jq_calls"] += 1
        error = controls._diagnostic(proc)
        if name == "error":
            _require(error == "jq_index")
            counts["index_errors"] += 1
            continue
        _require(not error and not proc.stderr)
        rows = [holmes_io.parse_object(line) for line in proc.stdout.splitlines()]
        _require(holmes_io._same_json(rows, expected[name]))
        observed[name] = proc.stdout
        result = _score(expr, rows)
        if name != "members":
            _require(result["addresses_unlinked"] == 6 and not result["ready_addressed"])
            counts[name + "_unlinked"] += result["addresses_unlinked"]
            continue
        # Each input contains two slices with the same per-member split.
        true, false = (
            2 * sum(size for size, flag in zip((split, 3 - split), flags, strict=True) if flag is state)
            for state in (True, False)
        )
        _require(result["ready_addressed"] == 2 * sum(f is True for f in flags))
        _require(tuple(result[k] for k in _PARTS) == (true, false, 6 - true - false, 0))
        counts["correct_partitions"] += 1
        for key in _PARTS:
            counts[key] += result[key]
        counts["flat_overstates_ready_addresses"] += result["address_entries"] > true
        counts["flat_overstates_ready_members"] += result["address_entries"] > result["ready_addressed"]
    return observed, result["addresses_ready"]


def experiment(run):
    counts = Counter()
    for first, second, reverse in product(_FLAGS, _FLAGS, (True, False)):
        (left, a), (right, b) = (_run(run, (first, second), s, reverse, counts) for s in (1, 2))
        _require(left["flat"] == right["flat"] and left["separate"] == right["separate"])
        _require(left["members"] != right["members"])
        counts["pairs"] += 1
        counts["same_flat_and_flags"] += 1
        counts["different_ready_address_counts"] += a != b
    return {"version": 1, "synthetic": True, "jq_version": controls._VERSION, "counts": dict(counts)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--jq", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        with controls._verified_jq(args.jq) as run:
            result = experiment(run)
    except Exception:  # noqa: BLE001 - keep local paths and jq output private
        parser.exit(2, "Could not verify synthetic readiness pairs.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()

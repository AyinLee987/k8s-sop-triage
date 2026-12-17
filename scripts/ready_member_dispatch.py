"""Measure an opt-in change of address layout on fixed synthetic Holmes requests.

Run only independently declared jq templates. Never run arbitrary model or
archived expressions. No cluster, model, or private transcript is needed.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from copy import deepcopy
from itertools import product
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_pool_controls as pool
from scripts import endpoint_controls
from scripts import endpoint_dispatch_repro as dispatch
from scripts import log_arguments_repro as upstream
from scripts import ready_address_controls as fixtures
from triage import (
    dispatch_response,
    endpoint_evidence,
    holmes_io,
    query_arguments,
    tool_evidence,
)

_PREFIX = '.items[] | select(.metadata.labels["cohort"] == "chosen") | {owner:.metadata.name,'
_SUFFIX = ",ports:[.ports[]?|.port]}"
_TEMPLATES = {
    "error": _PREFIX + "ready:[.endpoints[]?.addresses[]?.ip]" + _SUFFIX,
    "flat": _PREFIX + "ready:[.endpoints[]?.addresses[]?]" + _SUFFIX,
    "members": _PREFIX
    + "members:[.endpoints[]?|{addresses:[.addresses[]?],ready:.conditions.ready}]"
    + _SUFFIX,
}
_API = "discovery.k8s.io/v1"


def _require(ok):
    if not ok:
        raise ValueError("unverified synthetic member comparison")


def _prepare():
    original = dispatch._assistant(dispatch._request(1, _TEMPLATES["error"]))
    model = pool._model(original)
    baseline = dispatch_response.prepare_known_slice([], model, api_version=_API)
    _require(baseline.state == "unchanged")
    edit = dispatch_response.prepare_ready_members([], model, api_version=_API)
    _require(edit.state == "ready" and edit.positions == (1,))
    _require(holmes_io._same_json(model.model_dump(**dispatch_response._WIRE), original))
    changed = edit.message.model_dump(**dispatch_response._WIRE)
    flat = dispatch._assistant(dispatch._request(1, _TEMPLATES["flat"]))
    versions = {"error": original, "flat": flat, "members": changed}
    requests = {}
    for name, message in versions.items():
        request = dispatch._request(1, _TEMPLATES[name])
        _require(holmes_io._same_json(message, dispatch._assistant(request)))
        requests[name] = message["tool_calls"][0]
    return requests


def _fixture(flags, split, reverse):
    body, expected = fixtures._fixture(flags, split, reverse)
    doc = holmes_io.parse_object(body.decode("ascii"))
    rows = {"flat": [], "members": []}
    for i, item in enumerate(doc["items"]):
        owner = "first" if item["addressType"] == "IPv4" else "second"
        item["metadata"] = {"name": owner, "labels": {"cohort": "chosen"}}
        shared = {"owner": owner, "ports": [p["port"] for p in item["ports"]]}
        rows["flat"].append({**shared, **expected["flat"][i]})
        values = [{"addresses": m["a"], "ready": m["r"]} for m in expected["members"][i]["members"]]
        rows["members"].append({**shared, "members": values})
    excluded = deepcopy(doc["items"][0])
    excluded["metadata"] = {"name": "excluded", "labels": {"cohort": "other"}}
    doc["items"].insert(1, excluded)
    return (json.dumps(doc) + "\n").encode("ascii"), rows


def _invoke(api, run, request, name, payload, expected):
    expression = _TEMPLATES[name]
    params = dispatch._params(expression)

    def backend(sent):
        _require(holmes_io._same_json(sent, params))
        proc = run(expression, payload)
        diagnostic = endpoint_controls._diagnostic(proc)
        if name == "error":
            _require(diagnostic == "jq_index")
            rows = []
            error = "jq expression failed: " + proc.stderr.decode("utf8").strip()
        else:
            _require(not diagnostic and not proc.stderr)
            rows = [holmes_io.parse_object(line) for line in proc.stdout.splitlines()]
            _require(holmes_io._same_json(rows, expected[name]))
            error = None
        return {
            "scope": {**dispatch._SCOPE, "api_version": _API, "resource": dispatch._KIND},
            "matches_found": len(rows),
            "total_items_processed": 3,
            "results": rows,
            "stderr": error,
            "notes": [],
        }

    message, client = dispatch._dispatch(api, backend, request, [])
    _require(query_arguments.receipt_consistent(client, request, message))
    _require(tool_evidence.result_problem(client, params, message=message) is None)
    data = holmes_io.parse_object(client["result"]["data"])
    _require(data["total_items_processed"] == 3)
    summary = endpoint_evidence.summarize(params, data, address_states=True)
    if name == "error":
        _require(summary is None and data["matches_found"] == 0 and data["stderr"])
    else:
        _require(data["matches_found"] == 2 and holmes_io._same_json(data["results"], expected[name]))
        _require(summary and summary["address_entries"] == 6 and summary["slices_with_ports"] == 2)
    return summary, len(message["content"].encode("utf8"))


def experiment(api, run):
    counts = {name: Counter() for name in _TEMPLATES}
    requests = _prepare()
    saved = deepcopy(requests)
    for first, second, reverse, split in product(fixtures._FLAGS, fixtures._FLAGS, (False, True), (1, 2)):
        flags = (first, second)
        payload, expected = _fixture(flags, split, reverse)
        for name, request in requests.items():
            summary, size = _invoke(api, run, request, name, payload, expected)
            stats = counts[name]
            stats["calls"] += 1
            stats["message_bytes"] += size
            if name == "error":
                stats["index_errors"] += 1
                continue
            stats["matching_scopes"] += 1
            for k in fixtures._PARTS:
                stats[k] += summary[k]
            if name == "flat":
                _require(summary["addresses_unlinked"] == 6)
                continue
            true, false = (
                2 * sum(size for size, flag in zip((split, 3 - split), flags, strict=True) if flag is state)
                for state in (True, False)
            )
            _require(tuple(summary[k] for k in fixtures._PARTS) == (true, false, 6 - true - false, 0))
            stats["correct_partitions"] += 1
    _require(holmes_io._same_json(requests, saved))
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "jq_version": endpoint_controls._VERSION,
        "holmes_commit": upstream.SHA,
        "arms": counts,
    }


def reproduce(source, jq):
    api = upstream.load(source)
    with endpoint_controls._verified_jq(jq) as run:
        return experiment(api, run)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", required=True, type=Path)
    cli.add_argument("--jq", required=True, type=Path)
    args = cli.parse_args(argv)
    try:
        report = reproduce(args.source, args.jq)
    except Exception:  # noqa: BLE001 - upstream diagnostics and paths are private
        cli.exit(2, "Cannot verify synthetic dispatch or readiness evidence.\n")
    print(json.dumps(report, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()

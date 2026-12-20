"""Compare two ambiguous jq projections and two explicit alternatives on synthetic API pages."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import paged_query_controls as paged
from scripts import query_argument_controls as queries
from scripts import slice_pair_controls as lab
from scripts import table_selector_controls as table
from triage import holmes_io, query_review
from triage.redecision import require

# Fixed independent programs, never constructed from a trace.
_BASE = '.items[] | {service: .metadata.labels["kubernetes.io/service-name"], '
_COUNT = _BASE + (
    "yes: ([.endpoints[]? | select(.conditions.ready == true) | .addresses[]] | length), "
    "other: ([.endpoints[]? | select(.conditions.ready != true) | .addresses[]] | length)}"
)
_GROUPS = _BASE + (
    "yes: [.endpoints[]? | select(.conditions.ready == true) | .addresses], "
    "other: [.endpoints[]? | select(.conditions.ready != true) | .addresses]}"
)
_THREE = _BASE + (
    "yes: [.endpoints[]? | select(.conditions.ready == true) | .addresses], "
    "no: [.endpoints[]? | select(.conditions.ready == false) | .addresses], "
    "unset: [.endpoints[]? | select(.conditions.ready == null) | .addresses]}"
)
_API = _BASE + (
    "defaulted: [.endpoints[]? | select(.conditions.ready == true or .conditions.ready == null) | .addresses], "
    "no: [.endpoints[]? | select(.conditions.ready == false) | .addresses]}"
)
_PROGRAMS = {"count": _COUNT, "groups": _GROUPS, "three": _THREE, "api": _API}
_CASES = ("false", "true", "null", "missing_flag", "missing_conditions")


def fixture(case):
    require(case in _CASES)
    a = lab._slice("edge-a", "cart", "192.0.2.1", "192.0.2.2")
    a["endpoints"][0]["conditions"] = {"ready": True}
    focus = a["endpoints"][1]
    focus["addresses"].append("192.0.2.3")
    if case != "missing_conditions":
        focus["conditions"] = (
            {} if case == "missing_flag" else {"ready": {"true": True, "false": False, "null": None}[case]}
        )
    b = lab._slice("edge-b", "ship", "192.0.2.4")
    b["endpoints"][0]["conditions"] = {"ready": False}
    empty = lab._slice("edge-c", "empty")
    return [a, b, empty]


def expected(item):
    """Direct object oracle. Match single-flag semantics only, never claim a routable backend."""
    yes, no, unset, other, defaulted = [], [], [], [], []
    for endpoint in item["endpoints"]:
        flag = endpoint.get("conditions", {}).get("ready")
        require(flag is None or type(flag) is bool)
        group = endpoint["addresses"]
        if flag is True:
            yes.append(group)
        else:
            other.append(group)
        if flag is False:
            no.append(group)
        else:
            defaulted.append(group)
        if flag is None:
            unset.append(group)
    service = item["metadata"]["labels"]["kubernetes.io/service-name"]
    return {
        "count": {"service": service, "yes": sum(map(len, yes)), "other": sum(map(len, other))},
        "groups": {"service": service, "yes": yes, "other": other},
        "three": {"service": service, "yes": yes, "no": no, "unset": unset},
        "api": {"service": service, "defaulted": defaulted, "no": no},
    }


def _read(folder, template, mode, pages):
    params = {**lab._SCOPE, "jq_expr": _PROGRAMS[mode]}
    raw = paged.reply(folder, template, params, lab._URL, pages)
    data = holmes_io.parse_object(raw)
    require(data["scope"]["api_version"] == "discovery.k8s.io/v1")
    require(query_review._classify("jq", params, data) == "nonempty")
    truth = [expected(item)[mode] for page in pages for item in page]
    require(holmes_io._same_json(data["results"], truth))
    return data


def reproduce(source, jq):
    template = queries._templates(source)["jq"]
    totals = Counter()
    with table._sandbox(jq, query_tools=True) as folder:
        for split in (False, True):
            baseline = {}
            for case in _CASES:
                items = fixture(case)
                pages = [items[::-1][:1], items[::-1][1:]] if split else [items]
                result = {mode: _read(folder, template, mode, pages) for mode in _PROGRAMS}
                totals["variants"] += 1
                totals["calls"] += len(result)
                totals["pages"] += len(pages) * len(result)
                if case == "false":
                    baseline = result
                    continue
                if case == "true":
                    require(all(result[m] != baseline[m] for m in result))
                    totals["positive_controls"] += 1
                    continue
                totals["paired"] += 1
                for mode in _PROGRAMS:
                    totals[mode + "_equal"] += int(holmes_io._same_json(result[mode], baseline[mode]))
                require(result["count"] == baseline["count"] and result["groups"] == baseline["groups"])
                require(result["three"] != baseline["three"] and result["api"] != baseline["api"])
    return dict(totals)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps(reproduce(args.source, args.jq), sort_keys=True))

"""Read-only synthetic comparisons for two EndpointSlices of one Boutique service."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))

from scripts import decision_service_recovery as lab
from triage import service_decision, tool_evidence

_VARIANTS = ("name", "protocol", "empty", "both_match", "both_differ", "mixed", "not_ready", "unknown")
_GAPS = ("name", "protocol", "empty")
_require = lab._require


def _fixture(name, variant, first, flip):
    _require(variant in _VARIANTS and first in ("aligned", "slice_port"))
    result = lab._fixture(name, first)
    rows = result["endpointslices"][0]
    other = deepcopy(rows[0])
    other["metadata"]["name"] += "-other"
    other["endpoints"][0]["addresses"] = ["192.0.2.2"]
    if variant not in ("both_match", "both_differ"):
        other["ports"][0]["port"] += 1 if first == "aligned" else -1
    if variant in ("name", "protocol"):
        del other["ports"][0][variant]
    if variant == "empty":
        other["ports"] = []
    if variant in ("not_ready", "unknown"):
        other["endpoints"][0]["conditions"] = {"ready": False} if variant == "not_ready" else {}
    rows.append(other)
    if flip:
        rows.reverse()
    return result


def _reply(call, fixture):
    fn = call["function"]
    args = json.loads(fn["arguments"])
    kind = args["kind"]
    service = kind == "services"
    values = lab.trial._rows("service" if service else "slice", fixture[kind])
    failed = call["id"] == "address"
    data = {
        "scope": {
            **{k: args[k] for k in ("namespace", "field_selector", "label_selector")},
            "resource": kind,
            "api_version": "v1" if service else "discovery.k8s.io/v1",
        },
        "results": [] if failed else values,
        "matches_found": 0 if failed else len(values),
        "total_items_processed": 0 if failed else len(values),
        "notes": [],
        "stderr": lab._DIAGNOSTIC if failed else None,
    }
    meta = {"tool_name": fn["name"], "tool_call_id": call["id"]}
    echo = tool_evidence._ECHO + fn["arguments"] + tool_evidence._END
    return {
        "role": "tool",
        "name": fn["name"],
        "tool_call_id": call["id"],
        "content": echo + tool_evidence._META + json.dumps(meta) + json.dumps(data),
    }


def _history(name, fixture, reverse):
    result = []
    for batch in lab._inputs(name, True):
        result.append(batch)
        result.extend(_reply(c, fixture) for c in batch["tool_calls"][:: -1 if reverse else 1])
    return result


def _read(name, history):
    state = service_decision.preview(history, name, budget=0).summary
    result = json.loads(lab._answer(name, history))
    _require(result["service"] == name and result["evidence"] == {"service": [1], "slice": [3]})
    return state["need"], state["target_ready"], result["configuration"]


def collect():
    counts = Counter()
    for name in lab.control._PORTS:
        for first in ("aligned", "slice_port"):
            for variant in _VARIANTS:
                if (variant == "both_match" and first != "aligned") or (
                    variant == "both_differ" and first != "slice_port"
                ):
                    continue
                views = set()
                for flip in (False, True):
                    fixture = _fixture(name, variant, first, flip)
                    for reverse in (False, True):
                        views.add(_read(name, _history(name, fixture, reverse)))
                        counts["orders"] += 1
                _require(len(views) == 1)
                need, ready, verdict = views.pop()
                counts["cases"] += 1
                if variant in _GAPS:
                    counts["partial"] += 1
                    counts["partial_" + verdict] += 1
                    _require(ready == int(first == "aligned"))
                    counts["retained_matches"] += ready
                elif variant == "mixed":
                    _require(need == "conflict" and ready is None and verdict == "review")
                    counts["conflicts"] += 1
                else:
                    _require(verdict == ("matched" if first == "aligned" else "slice_port_difference"))
                    counts["controls"] += 1
    return {"version": 1, "services": len(lab.control._PORTS), "counts": counts}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))

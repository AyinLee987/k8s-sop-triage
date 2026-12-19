"""Exercise fixed ReplicaSet projections in the pinned Holmes script, using only canned API pages."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import paged_query_controls as paged
from scripts import query_argument_controls as queries
from scripts import table_selector_controls as table
from triage import drift_repair, holmes_io
from triage.redecision import require

_URL = "/apis/apps/v1/namespaces/boutique/replicasets?limit=500"
_KEY = "deployment.kubernetes.io/revision"
_ORDERS = ("ndrtvi", "ndritv", "ndrtva", "ndrtv", "ntdva")
_TABLE = {
    "n": ".metadata.name",
    "d": ".spec.replicas",
    "r": ".status.readyReplicas",
    "t": ".metadata.creationTimestamp",
    "v": ".metadata.annotations.deployment.kubernetes.io/revision",
    "i": ".spec.template.spec.containers[0].image",
    "a": ".spec.template.spec.containers[*].image",
}
_JQ = {
    **_TABLE,
    "v": '.metadata.annotations["deployment.kubernetes.io/revision"]',
    "a": "[.spec.template.spec.containers[]? | .image]",
}
_SCOPE = {"kind": "replicasets", "namespace": "boutique", "field_selector": None, "label_selector": None}


def _fixed(order):
    require(order in (*_ORDERS, "nv"))
    columns = ",".join(f"{k.upper()}:{_TABLE[k]}" for k in order)
    fn = {"name": "kubernetes_tabular_query", "arguments": json.dumps({**_SCOPE, "columns": columns})}
    request = {"id": "fixture", "type": "function", "function": fn}
    h = [{"role": "assistant", "content": "", "tool_calls": [request]}]
    preview = drift_repair.preview_revision_query(h, compacted=False, issued=1)
    fields = ", ".join(f"c{i}: {_JQ[k]}" for i, k in enumerate(order, 1))
    fixed = {**_SCOPE, "jq_expr": ".items[] | {" + fields + "}"}
    require(preview.state == "confirm_revision_query" and preview.column == order.index("v") + 1)
    require(holmes_io._same_json(preview.params, fixed))
    return fixed


def _fixtures():
    for i, (name, rev) in enumerate([("present", "17"), ("missing", None), ("blank", ""), ("zero", "0")]):
        timestamp = f"2026-01-0{i + 1}T00:00:00Z"
        images = [f"demo:v{i}", "sidecar:v2"]
        annotations = {"deployment": "decoy", _KEY + "-history": "not-a-revision"}
        if rev is not None:
            annotations[_KEY] = rev
        values = {
            "n": name,
            "v": rev,
            "d": i + 1,
            "t": timestamp,
            "r": i if i else None,
            "i": images[0],
            "a": images,
        }
        yield (
            {
                "apiVersion": "apps/v1",
                "kind": "ReplicaSet",
                "metadata": {
                    "name": name,
                    "namespace": "boutique",
                    "creationTimestamp": timestamp,
                    "annotations": annotations,
                },
                "spec": {
                    "replicas": i + 1,
                    "template": {"spec": {"containers": [{"image": img} for img in images]}},
                },
                "status": {"readyReplicas": i} if i else {},
            },
            values,
        )


def _expected(order, values):
    return {f"c{i}": values[key] for i, key in enumerate(order, 1)}


def reproduce(source, jq):
    template = queries._templates(source)["jq"]
    totals = Counter()
    rows, values = zip(*_fixtures(), strict=True)
    expected = {v["n"]: v for v in values}
    with table._sandbox(jq, query_tools=True) as folder:
        for order in ("nv", *_ORDERS):
            fixed = _fixed(order)
            for pages in ([rows], [rows[:2], rows[2:]], [rows[::-1][:2], rows[::-1][2:]], [[]]):
                # The sandbox runs only the independently specified fixed request. No archive inputs.
                raw = paged.reply(folder, template, fixed, _URL, pages)
                data = holmes_io.parse_object(raw)
                scope = data["scope"]
                require(scope["resource"] == "replicasets" and scope["api_version"] == "apps/v1")
                require(
                    scope["namespace"] == "boutique"
                    and not scope["field_selector"]
                    and not scope["label_selector"]
                )
                got = data["results"]
                label = "name_value" if order == "nv" else "all_columns"
                totals[label + "_calls"] += 1
                totals["pages"] += len(pages)
                if not pages[0]:
                    require(got == [])
                    totals["empty_calls"] += 1
                    continue
                require(len(got) == len(expected) and {item["c1"] for item in got} == expected.keys())
                for item in got:
                    require(holmes_io._same_json(item, _expected(order, expected[item["c1"]])))
                    totals[label + "_rows"] += 1
                    totals[label + "_cells"] += len(item)
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--jq", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(reproduce(args.source, args.jq), sort_keys=True))

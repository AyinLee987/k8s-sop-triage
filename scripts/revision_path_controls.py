"""Check revision field dependence with pinned jq and fixed synthetic ReplicaSet data only."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.endpoint_controls import _verified_jq
from triage.metadata_projection import revision_request
from triage.redecision import require

_KEY = "deployment.kubernetes.io/revision"
_FIELDS = (
    '.metadata.annotations["deployment.kubernetes.io/revision"]',
    r'.metadata.annotations["deployment.kubernetes.io\u002frevision"]',
    ".metadata.annotations",
    ".metadata.creationTimestamp",
    ".spec.template",
    ".spec.template.spec.containers[0].image",
    "[.spec.template.spec.containers[] | {name,image,env:[.env[]? | {name,value}]}]",
)
_HEADS = ("", 'select(.metadata.name=="cart-a")|', 'select(.metadata.name|test("^cart-"))|')
# One independent change per object, with matching names even under selection.
_CHANGES = ({}, {"revision": "9"}, {"other": "new"}, {"template": "17"}, {"image": "build:5"})


def _data(*, revision="8", other="old", template="16", image="build:4"):
    record = {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "metadata": {
            "name": "cart-a",
            "creationTimestamp": "2026-01-01T01:00:00Z",
            "annotations": {_KEY: revision, "sample": other},
        },
        "spec": {
            "template": {
                "metadata": {"annotations": {_KEY: template}},
                "spec": {
                    "containers": [
                        {"name": "cart", "image": image, "env": [{"name": "TAG", "value": "stable"}]}
                    ]
                },
            }
        },
    }
    return json.dumps({"apiVersion": "apps/v1", "kind": "ReplicaSetList", "items": [record]}).encode()


def _observed(rows):
    baseline, revision, other, template, image = rows
    require(
        all(
            type(row) is dict and row.keys() == {"name", "revision"} and row["name"] == "cart-a"
            for row in rows
        )
    )
    if baseline == revision:
        require(other == baseline)
        return "not_projected"
    require(template == image == baseline)
    return "map" if other != baseline else "key"


def _check(expr):
    return revision_request({"kind": "replicasets", "namespace": "sample", "jq_expr": expr})


def verify(path):
    counts = Counter()
    with _verified_jq(path) as run:
        for head in _HEADS:
            for field in _FIELDS:
                expr = ".items[] | " + head + "{name:.metadata.name,revision:" + field + "}"
                rows = []
                for change in _CHANGES:
                    process = run(expr, _data(**change))
                    require(process.returncode == 0 and not process.stderr)
                    rows.append(json.loads(process.stdout))
                seen = _observed(rows)
                require(_check(expr) == {"target": seen, "selected": bool(head)})
                counts[seen] += 1
                counts["alias_false_positive"] += int(seen == "not_projected")
                counts["template_sensitive"] += int(rows[0] != rows[3])
                counts["image_sensitive"] += int(rows[0] != rows[4])
                counts["queries"] += len(rows)
        # Reading the key need not produce any visible data. A sibling can even suppress every row.
        for head, sibling in (('select(.metadata.name=="absent")|', ""), ("", ",other:empty")):
            expr = ".items[]|" + head + "{r:" + _FIELDS[0] + sibling + "}"
            process = run(expr, _data())
            require(process.returncode == 0 and not process.stderr and not process.stdout)
            require(_check(expr) == (None if sibling else {"target": "key", "selected": True}))
            counts["empty_controls"] += 1
            counts["queries"] += 1
    return counts


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--jq", type=Path, required=True)
    try:
        print(json.dumps(verify(cli.parse_args().jq), sort_keys=True))
    except Exception:  # noqa: BLE001
        raise SystemExit("Could not verify fixed jq controls.") from None

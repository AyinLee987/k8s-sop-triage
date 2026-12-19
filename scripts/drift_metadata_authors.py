"""Check only fixed, public author drafts. Run the table projections separately in client-go."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from scripts import endpoint_controls
from triage import decision_metadata, holmes_io
from triage.redecision import require

_FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/metadata_authors.json"
_MAPS = {
    "A": ("replicasets", "annotations", "deployment.kubernetes.io/revision", "17"),
    "B": ("endpointslices", "labels", "kubernetes.io/service-name", "web"),
}
_STANDARD = {"C": ("pods", ".status.phase"), "D": ("services", ".spec.type")}


def _fixed(key):
    if key in _MAPS:
        kind, field, name, _ = _MAPS[key]
        value = f".metadata.{field}[{json.dumps(name)}]"
        return "kubernetes_jq_query", {
            "namespace": "boutique",
            "kind": kind,
            "jq_expr": ".items[] | {name: .metadata.name, value: " + value + "}",
        }
    kind, path = _STANDARD[key]
    return "kubernetes_tabular_query", {
        "namespace": "boutique",
        "kind": kind,
        "columns": "NAME:.metadata.name,VALUE:" + path,
    }


def _execute(key, run):
    _, field, name, value = _MAPS[key]

    def row(label, data):
        return {"metadata": {"name": label, field: data}}

    items = [
        row("complete", {name: value}),
        row("missing", {}),
        row("decoy", {name: value, name.split(".")[0]: "other"}),
    ]
    expected = [
        {"name": it["metadata"]["name"], "value": val}
        for it, val in zip(items, [value, None, value], strict=True)
    ]
    # Pass only the compiled-in control, never a candidate from a file.
    expr = _fixed(key)[1]["jq_expr"]
    result = run(expr, json.dumps({"items": items}).encode("utf8"))
    require(result.returncode == 0 and not result.stderr)
    actual = [holmes_io.parse_object(line) for line in result.stdout.decode("utf8").splitlines()]
    require(holmes_io._same_json(expected, actual))


def verify(data, run=None):
    drafts = data["proposals"]
    require(set(drafts) == set("ABCD"))
    require([r["tasks"] for r in data["authors"]] == ["ACBD", "BDCA", "DABC"])
    for row in data["authors"]:
        require(row["review"] == [])
        batch = []
        for i, key in enumerate(row["tasks"], 1):
            name, params = _fixed(key)
            require(holmes_io._same_json(drafts[key], {"tool": name, "params": params}))
            batch.append(
                (
                    i,
                    {
                        "type": "function",
                        "id": str(i),
                        "function": {"name": name, "arguments": json.dumps(params)},
                    },
                )
            )
        require(not list(decision_metadata.checks(1, batch)))
    if run:
        for key in _MAPS:
            _execute(key, run)
    return {
        "authors": len(data["authors"]),
        "drafts": 12,
        "unique": len(drafts),
        "edits": 0,
        "jq_rows_verified": 6 if run else 0,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--jq", type=Path, required=True)
    args = cli.parse_args()
    with endpoint_controls._verified_jq(args.jq) as execute:
        print(json.dumps(verify(holmes_io.parse_object(_FIXTURE.read_text(encoding="utf8")), execute)))

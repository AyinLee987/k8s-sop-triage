"""One follow-up on two synthetic EndpointSlices, with fixed command outputs and mock API pages."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import (
    drift_metadata_authors as authors,
)
from scripts import (
    paged_query_controls as paged,
)
from scripts import (
    query_argument_controls as queries,
)
from scripts import (
    table_column_controls as columns,
)
from triage import holmes_io, query_review
from triage.redecision import require

_PRINTER = Path(__file__).resolve().parents[1] / "experiments/tableprinter/printer.json"
_URL = "/apis/discovery.k8s.io/v1/namespaces/boutique/endpointslices?limit=500"
_LABEL = "kubernetes.io/service-name"


def _objects(missing):
    # Match the two named objects in experiments/tableprinter/main.go.
    return [
        {
            "apiVersion": "discovery.k8s.io/v1",
            "kind": "EndpointSlice",
            "metadata": {"name": name, "labels": {} if missing and name == "edge-a" else {_LABEL: value}},
        }
        for name, value in [("edge-a", "frontend"), ("edge-b", "internal")]
    ]


def _keyed(pairs):
    require(len(pairs) == 2 and {name for name, _ in pairs} == {"edge-a", "edge-b"})
    return dict(pairs)


def _table_values(reply, variant):
    # Fixed digest-checked fixture only. Real table values may contain spaces.
    rows = [r.split() for r in reply["rows"]]
    if variant == "dropped":
        require(all(len(r) == 1 for r in rows))
        return _keyed([(name, None) for (name,) in rows])
    require(variant == "repaired" and all(len(r) == 2 for r in rows))
    return _keyed([(n, None if v == "<none>" else v) for n, v in rows])


def _request():
    _, params = authors._fixed("B")
    return {**params, "field_selector": None, "label_selector": None}


def _jq_values(data):
    require(query_review._classify("jq", _request(), data) == "nonempty")
    require(data["scope"]["api_version"] == "discovery.k8s.io/v1")
    require(data["total_items_processed"] == data["matches_found"] == 2)
    pairs = []
    for item in data["results"]:
        require(type(item) is dict and item.keys() == {"name", "value"})
        pairs.append((item["name"], item["value"]))
    return _keyed(pairs)


def reproduce(source, jq):
    fixtures = columns._load(_PRINTER)
    table = columns.table._template(source)
    template = queries._templates(source)["jq"]
    stats = Counter()
    with columns.table._sandbox(jq, query_tools=True) as folder:
        for missing in (False, True):
            expected = {"edge-a": None if missing else "frontend", "edge-b": "internal"}
            case = "slice_missing" if missing else "slice_complete"
            replies = {}
            for item in fixtures:
                if item["case"] != case or item["variant"] == "original":
                    continue
                reply = columns._reply(folder, table, item)
                columns._check_reply(item, reply)
                replies[item["variant"]] = _table_values(reply, item["variant"])
            require(replies["dropped"] == dict.fromkeys(expected))
            require(replies["repaired"] == expected)
            stats["cases"] += 1
            stats["printer_target_values"] += int(replies["repaired"]["edge-a"] is not None)
            stats["dropped_target_values"] += int(replies["dropped"]["edge-a"] is not None)
            left, right = _objects(missing)
            layouts = ([[left, right]], [[left], [right]], [[right], [left]])
            for pages in layouts:
                payload = paged.reply(folder, template, _request(), _URL, pages)
                values = _jq_values(holmes_io.parse_object(payload))
                require(values == expected)
                stats.update(jq_calls=1, jq_pages=len(pages), jq_rows=len(values))
                if len(pages) == 1:
                    stats["jq_target_values"] += int(values["edge-a"] is not None)
    return dict(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--jq", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(reproduce(args.source, args.jq), sort_keys=True))

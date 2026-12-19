"""Cross the API selector with a second, literal jq selector on fixed ReplicaSet inputs only."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from itertools import product
from pathlib import Path
from urllib.parse import quote

from scripts import paged_query_controls as paged
from scripts import query_argument_controls as queries
from scripts import release_goal_controls as samples
from scripts import revision_projection_controls as fixtures
from scripts import table_selector_controls as table
from triage import holmes_io
from triage.redecision import require


def cases():
    # Reviewable constants. No text from a caller, stored request or tool reply.
    for op, named, whole, found, same in product(
        ("=", "=="), (False, True), (False, True), (False, True), (False, True)
    ):
        field = "metadata.name" + op + "cart-blue"
        target = "cart-blue" if same else "cart-green"
        name = "n:.metadata.name," if named else ""
        path = (
            ".metadata.annotations" if whole else '.metadata.annotations["deployment.kubernetes.io/revision"]'
        )
        expr = '.items[]|select(.metadata.name=="' + target + '")|{' + name + "r:" + path + "}"
        args = {**fixtures._SCOPE, "field_selector": field, "jq_expr": expr}
        # The selector library was checked separately. The local API stand-in
        # supplies its result, never both objects under a single name.
        blue, green = samples._objects(None)
        require([blue["metadata"]["name"], green["metadata"]["name"]] == ["cart-blue", "cart-green"])
        value = blue["metadata"]["annotations"]
        row = {"r": value if whole else value[fixtures._KEY]}
        if named:
            row["n"] = "cart-blue"
        yield args, ([blue] if found else []), ([row] if found and same else []), same


def run(source, jq):
    template = queries._templates(source)["jq"]
    stats = Counter()
    with table._sandbox(jq, query_tools=True) as folder:
        for args, objects, expected, same in cases():
            url = fixtures._URL + "&fieldSelector=" + quote(args["field_selector"], safe="")
            text, reads = paged._capture(folder, template, args, url, [objects])
            data = holmes_io.parse_object(text)
            require(reads == 1 and data["stderr"] is None and not data["notes"])
            require(
                data["scope"]
                == {
                    "api_version": "apps/v1",
                    "resource": "replicasets",
                    "namespace": "boutique",
                    "field_selector": args["field_selector"],
                    "label_selector": None,
                }
            )
            require(data["total_items_processed"] == len(objects))
            require(
                data["matches_found"] == len(expected) and holmes_io._same_json(data["results"], expected)
            )
            stats["captures"] += 1
            stats["same" if same else "different"] += 1
            if objects:
                stats["same_returned" if same else "different_returned"] += len(expected)
            else:
                stats["empty_input"] += 1
    require(stats["captures"] == 32)
    return stats


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    options = cli.parse_args()
    try:
        print(json.dumps(run(options.source, options.jq), sort_keys=True))
    except Exception:  # noqa: BLE001
        raise SystemExit("Unable to check the synthetic name selectors.") from None

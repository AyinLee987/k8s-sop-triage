"""Counterfactual later vs parallel reads from sealed projections. No saved filters or live APIs."""

from __future__ import annotations

import argparse
import json
from copy import deepcopy
from pathlib import Path

from experiments.tableprinter import deployment_inventory as inventory
from scripts import deployment_inventory_controls as controls
from scripts import drift_prefix_containers as followup
from scripts import inventory_self_check as trial
from scripts import paged_query_controls as paged
from scripts import query_argument_controls as queries
from scripts import table_selector_controls as table
from triage import decision_columns, holmes_io
from triage.redecision import require


def _read(folder, template, call, *, split=False, changed=False, malformed=False):
    args = call["arguments"]
    ns = args["namespace"]
    rows = list(inventory.objects(ns, changed))
    if malformed:
        require(ns == inventory.EAST)
        rows[1]["spec"]["template"]["spec"]["containers"].append({})
    pages = [rows[:1], rows[1:]] if split else [rows]
    url = f"/apis/apps/v1/namespaces/{ns}/deployments?limit=500"
    output = paged.reply(folder, template, {**controls.params(ns), **args}, url, pages)
    return call["name"], args, holmes_io.parse_object(output)


def _compare(source, east, west):
    original = controls.history([source])
    checks = list(decision_columns.container_receipts(original))
    require(checks == [{"turn": 1, "issued": 1, "visible_from": 2, "column": 5, "field": "name"}])
    parallel = controls.history([source, east, west])
    require(not followup.trace(parallel, checks))
    later = original + controls.history([east, west], offset=1)[1:]
    pages = followup.trace(later, checks)
    if not pages:
        return 0
    [page] = pages
    require(page["issued"] == 2 and page["prior_issued"] == 1 and page["visible_from"] == 3)
    require(page["objects"] == 3 and page["second_visible"] == 2 and page["second_unknown"] == 1)
    require("no_second" not in page and page["second_missing_image"] == 0)
    return 1


def run(source, jq, capture):
    templates = queries._templates(source)
    east = inventory.EAST
    captures = holmes_io.parse_object(capture.read_bytes())[east]["name_first"]
    cases = linked = ambiguous = 0
    with table._sandbox(jq, query_tools=True) as folder:
        tables = [controls.table_reply(folder, templates["table"], east, "name_first", p) for p in captures]
        require(len(tables) == 2 and tables[0] == tables[1] and tables[0]["stderr"] == inventory.ERROR)
        args = {"kind": "deployments", "namespace": east, "columns": inventory.COLUMNS["name_first"]}
        full = {**controls.params(east), **args, "filter_pattern": None}
        for who, (a, b) in trial._calls().items():
            template = templates["jq"]
            labels = trial._LABELS[who]
            west = _read(folder, template, b)
            trial._check(labels, inventory.WEST, west[2])
            original = _read(folder, template, a)
            trial._check(labels, east, original[2])
            # An invalid second entry and an absent second entry are indistinguishable here.
            require(_read(folder, template, a, malformed=True) == original)
            ambiguous += 1
            for split in (False, True):
                for changed in (False, True):
                    result = _read(folder, template, a, split=split, changed=changed)
                    expected = deepcopy(original[2])
                    if changed:
                        expected["results"][0][labels[-1]] = "store/audit:8"
                    require(holmes_io._same_json(expected, result[2]))
                    for sent in (args, full):
                        table_call = ("kubernetes_tabular_query", sent, tables[int(changed)])
                        linked += _compare(table_call, result, west)
                        cases += 1
    return {
        "eligible": cases,
        "linked": linked,
        "parallel_rejected": cases,
        "other_namespace_rejected": cases,
        "indistinguishable_null_pairs": ambiguous,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "jq", "capture"):
        cli.add_argument("--" + key, type=Path, required=True)
    print(json.dumps(run(**vars(cli.parse_args())), sort_keys=True))

"""Fixed paired ReplicaSet reads. Only the reviewed literals here enter the pinned jq template."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from scripts import paged_query_controls as paged
from scripts import query_argument_controls as queries
from scripts import revision_projection_controls as fixtures
from scripts import table_selector_controls as table
from triage import holmes_io, release_goal
from triage.redecision import require

_GOALS = ("revision", "first_image")
_EXPR = {
    "id": ".items[] | {n: .metadata.name}",
    "revision": '.items[] | {n: .metadata.name, x: .metadata.annotations["deployment.kubernetes.io/revision"]}',
    "first_image": ".items[] | {n: .metadata.name, x: .spec.template.spec.containers[0].image}",
    "both": '.items[] | {n: .metadata.name, x: .spec.template.spec.containers[0].image, y: .metadata.annotations["deployment.kubernetes.io/revision"]}',
}


def _objects(change):
    require(change in (None, *_GOALS))
    a, b = (deepcopy(item) for item, _ in list(fixtures._fixtures())[:2])
    a["metadata"]["name"] = "cart-blue"
    b["metadata"]["name"] = "cart-green"
    b["metadata"]["annotations"][fixtures._KEY] = "19"
    if change == "revision":
        a["metadata"]["annotations"][fixtures._KEY] = "18"
    elif change == "first_image":
        a["spec"]["template"]["spec"]["containers"][0]["image"] = "demo:v9"
    return [a, b]


def _args(key):
    return {**fixtures._SCOPE, "jq_expr": _EXPR[key]}


def _changes(before, after):
    require(len(before) == len(after) == 2)
    require(before[1] == after[1] and before[0].keys() == after[0].keys())
    require(before[0]["n"] == after[0]["n"] == "cart-blue" and before[1]["n"] == "cart-green")
    return not holmes_io._same_json(before[0], after[0])


def _read(folder, template, key, change, *, split):
    fixed = _args(key)
    a, b = _objects(change)
    pages = [[a], [b]] if split else [[a, b]]
    data = holmes_io.parse_object(paged.reply(folder, template, fixed, fixtures._URL, pages))
    require(
        data["scope"]
        == {
            "api_version": "apps/v1",
            "resource": "replicasets",
            "namespace": "boutique",
            "label_selector": None,
            "field_selector": None,
        }
    )
    return data["results"]


def _draft(key, declaration):
    fn = {"name": "kubernetes_jq_query", "arguments": json.dumps(_args(key))}
    return {
        "role": "assistant",
        "content": "" if declaration is None else f"[[release:{declaration}]]",
        "tool_calls": [{"id": "synthetic", "type": "function", "function": fn}],
    }


def _compare(key, visible):
    # The tool body is identical under conflicting tickets and declarations.
    totals = Counter()
    for goal in (*_GOALS, None):
        history = [{"role": "user", "content": "Release check"}]
        for declaration in (*_GOALS, None):
            finish = release_goal.begin(history, namespace="boutique", required=goal, compacted=False)
            row = finish([*history, _draft(key, declaration)], compacted=False)
            require(row["declared"] == declaration)
            if goal is None:
                require(row["state"] == "unassigned")
                totals["unassigned"] += 1
                continue
            expected = "requested" if visible[goal] else "missing"
            require(row["state"] == expected and row["requested_by"] == ([1] if visible[goal] else []))
            totals["checks_" + expected] += 1
            if declaration and declaration != goal:
                totals["conflicting_declarations"] += 1
                totals["wrong_if_using_declaration"] += int(visible[goal] != visible[declaration])
    return totals


def run(source, jq):
    template = queries._templates(source)["jq"]
    total = Counter()
    with table._sandbox(jq, query_tools=True) as folder:
        for key in _EXPR:
            results = {}
            for change in (None, *_GOALS):
                page = _read(folder, template, key, change, split=False)
                split = _read(folder, template, key, change, split=True)
                require(holmes_io._same_json(page, split))
                results[change] = page
                total["captures"] += 2
            visible = {g: _changes(results[None], results[g]) for g in _GOALS}
            require(all(show == (key in ("both", g)) for g, show in visible.items()))
            total["takes_both_or_neither"] += int(len(set(visible.values())) == 1)
            total["opposite_outcomes"] += int(len(set(visible.values())) == 2)
            total.update(_compare(key, visible))
            for shown in visible.values():
                total["cases"] += 1
                total["sensitive" if shown else "unchanged"] += 1
                # Compare only to the heuristic "should always read the previous revision field".
                total["always_revision_false_alarm"] += int(shown and not visible["revision"])
                total["always_revision_miss"] += int(not shown and visible["revision"])
    return total


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "jq"):
        cli.add_argument("--" + name, type=Path, required=True)
    print(json.dumps(run(**vars(cli.parse_args())), sort_keys=True))

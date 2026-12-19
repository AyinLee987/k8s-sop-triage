"""Synthetic mixed-length Deployment lists. No recorded calls, binaries or network."""

from copy import deepcopy

import pytest

from experiments.tableprinter import deployment_inventory as inventory
from scripts import deployment_inventory_controls as controls
from triage import drift_prompt


@pytest.mark.parametrize("ns,n", [("shop-east", 1), ("shop-west", 2)])
def test_inventory_changes_one_second_image_only(ns, n):
    items = list(inventory.objects(ns))
    changed = list(inventory.objects(ns, True))
    templates = [r["spec"]["template"]["spec"] for r in items]
    assert [len(t["containers"]) for t in templates] == [2, n, 3]
    assert all(
        t["initContainers"] and r["metadata"]["namespace"] == ns
        for r, t in zip(items, templates, strict=True)
    )
    assert items != changed
    templates[0]["containers"][1]["image"] = "store/audit:8"
    assert items == changed


def _entry(ns, key, error):
    args = {**controls.params(ns), "columns": inventory.COLUMNS[key], "filter_pattern": None}
    reply = {
        "count": 0,
        "header": None,
        "rows": [],
        "stderr": error,
        "notes": [],
        "scope": {"namespace": ns, "field_selector": None, "label_selector": None},
    }
    return "kubernetes_tabular_query", args, reply


def test_counterexample_is_tied_to_the_call_and_only_verifiable_after_the_reply():
    good = _entry("shop-west", "first", None)
    bad = _entry("shop-east", "image", inventory.ERROR)
    rows = controls.history([bad, good])
    assert rows[2]["tool_call_id"] == "inventory-2"
    before = deepcopy(rows)
    assert not drift_prompt.verified_step(rows[:2], phase="tools", compacted=False)["phase_actions"]
    [issue] = drift_prompt.verified_batch(rows, compacted=False)["actions"]
    assert (issue["issued"], issue["verified_by"], issue["kind"]) == (1, "reply", "container_index")
    assert rows == before


def test_refuse_any_other_jq_control_before_creating_a_script():
    with pytest.raises(ValueError):
        controls.jq_reply(None, None, {**controls.params("shop-east"), "jq_expr": "."})

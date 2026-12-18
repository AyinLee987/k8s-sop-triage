"""A name discrepancy is grounds to recheck identity, never a repair or a claim that a Pod is gone."""

import json
from copy import deepcopy

import pytest
from test_log_target import _ARGS, _POD, _events, _review
from test_table_dispatch import _prefix
from test_trajectory_cost import result

from triage import dispatch_draft, dispatch_review

_EXPR = ".items[] | {name:.metadata.name}"
_SHORT = "frontend-c7b98c84-x9k6v"


def _pods(names=(_POD,), expr=_EXPR, *, rows=None, scope=None, params=None, **body):
    rows = [{"name": name} for name in names] if rows is None else rows
    data = {
        "results": rows,
        "matches_found": len(rows),
        "total_items_processed": len(rows),
        **body,
    }
    return _events(
        expr=expr,
        params={"kind": "pods", **(params or {})},
        scope={"resource": "pods", **(scope or {})},
        **data,
    )


def _logs(name=_SHORT):
    return result(params={**_ARGS, "pod_name": name})


@pytest.mark.parametrize("i", range(10))
@pytest.mark.parametrize("width", [1, 2])
def test_omissions_in_any_position_keep_private_names_out_of_the_summary(i, width):
    stem, part, suffix = _POD.rsplit("-", 2)
    pod = "-".join((stem, part[:i] + part[i + width :], suffix))
    prefix = _prefix([_pods(), result(name="other")], [_logs(pod)])
    before = deepcopy(prefix)
    assert not dispatch_review.plan(prefix).items
    (item,) = _review(prefix)
    row = item.summary
    assert row["reason"] == "pod_name_gap" and row["prior"] == [1]
    assert row["action"] == "verify" and "UID" in row["advice"]
    assert item.params is None and pod not in json.dumps(row)
    assert dispatch_draft.prepare(prefix, static_checks=True).state == "unchanged"
    assert prefix == before


@pytest.mark.parametrize(
    "inventory",
    [
        _pods([_SHORT]),
        _pods([_POD, _SHORT]),
        _pods([_POD, _POD]),
        _pods([_POD, "frontend-c7b98c841-x9k6v"]),
        _pods(["worker-c749b98c84-x9k6v"]),
        _pods(["frontend-c749b98c84-x9k6w"]),
        _pods(["frontend-f7b98c84-x9k6v"]),
        _pods(["frontend-c71b298c84-x9k6v"]),
        _pods([_POD, None]),
        _pods(expr=".items[] | {name:.spec.nodeName}"),
        _pods(expr=".items[] | {name:.metadata.name,name:.metadata.name}"),
        _pods(expr=".items[] | select(.metadata.name) | {name:.metadata.name}"),
        _pods(expr=_EXPR + ' | .name += "suffix"'),
        _pods(expr=".items[] | {"),
        _pods(expr=42),
        _pods(total_items_processed=2),
        _pods(notes=["partial"]),
        _pods(scope={"namespace": "other"}),
        _pods(params={"label_selector": "x"}, scope={"label_selector": "x"}),
        _pods(rows=[{"name": _POD, "phase": "Running"}]),
        _pods(
            expr=".items[]|{name:.metadata.name,namespace:.metadata.namespace}",
            rows=[{"name": _POD, "namespace": "other"}],
        ),
    ],
)
def test_an_ambiguous_name_incomplete_list_or_untrusted_projection_is_not_enough(
    inventory,
):
    assert not _review(_prefix([inventory], [_logs()]))


@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_inventories_cannot_be_decided_by_response_order(reverse):
    items = [_pods(), _pods(["frontend-c7b98c841-x9k6v"])]
    if reverse:
        items.reverse()
    assert not _review(_prefix(items, [_logs()]))
    assert not _review(_prefix([items[0]], [items[1]], [_logs()]))
    assert not _review(_prefix([items[0]], [_pods(total_items_processed=2)], [_logs()]))


def test_same_batch_is_not_available_and_nested_projection_keeps_the_top_level_name():
    item = _pods(
        expr=".items[] | {name:.metadata.name,containers:[.status.containerStatuses[]? | {name:.name}]}",
        rows=[{"name": _POD, "containers": [{"name": "private-container"}]}],
    )
    assert not _review(_prefix([item, _logs()]))
    (note,) = _review(_prefix([item], [_logs()]))
    assert note.summary["reason"] == "pod_name_gap"
    assert "private-container" not in repr(note)


def test_prior_deletion_has_priority_over_a_similar_current_name():
    item = _pods(["frontend-c749b98c84-x9k6v"])
    event = {
        "t": "2025-01-01T00:00:00Z",
        "type": "Normal",
        "reason": "SuccessfulDelete",
        "obj": "ReplicaSet/" + _SHORT.rpartition("-")[0],
        "msg": "Deleted pod: " + _SHORT,
    }
    (note,) = _review(_prefix([_events(event)], [item], [_logs()]))
    assert note.summary["reason"] == "pod_delete_event" and note.summary["prior"] == [1]

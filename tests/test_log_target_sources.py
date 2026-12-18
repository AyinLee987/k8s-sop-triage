"""Earlier inventories and deletion events must agree across request, visible text and archive."""

import json
from copy import deepcopy

import pytest
from test_log_target import _LINE, _POD, _events, _review
from test_log_target_name import _SHORT, _logs, _pods
from test_table_dispatch import _prefix
from test_tool_localization_query import _raw

from scripts import dispatch_comparison
from triage import log_target


@pytest.mark.parametrize(
    "alias", ["Pods", "pods", "PODS", "pod", "PO", "pods.v1", "v1/pods"]
)
@pytest.mark.parametrize("reverse", [False, True])
def test_a_second_inventory_with_an_exact_or_unverifiable_name_vetoes_the_gap(
    alias, reverse
):
    sources = [_pods(), _pods([_SHORT], params={"kind": alias})]
    if reverse:
        sources.reverse()
    assert not _review(_prefix(sources, [_logs()]))
    assert not _review(_prefix([sources[0]], [sources[1]], [_logs()]))


@pytest.mark.parametrize(
    "path,good,bad",
    [
        ("namespace", "boutique", "elsewhere"),
        ("name", _POD, _SHORT),
        (
            "",
            {"name": _POD, "namespace": "boutique"},
            {"name": _SHORT, "namespace": "boutique"},
        ),
    ],
)
def test_every_alias_of_the_projected_identity_must_agree(path, good, bad):
    key = ".metadata" + ("." + path if path else "")
    expr = ".items[] | {name:.metadata.name,extra:" + key + "}"

    def view(value):
        item = _pods(expr=expr, rows=[{"name": _POD, "extra": value}])
        return _review(_prefix([item], [_logs()]))

    assert view(good)[0].summary["reason"] == "pod_name_gap"
    assert not view(bad)


def _inputs(events):
    if events:
        return [_events(), _events(_LINE, log_target._TEXT)], [_logs(_POD)]
    return [_pods(), _pods(expr=".items[] | {name: .metadata.name}")], [_logs()]


@pytest.mark.parametrize("events", [False, True])
def test_keep_all_supporting_calls_in_issue_order_before_and_after_receipt_audit(
    events,
):
    raw = _raw(*_inputs(events))
    messages = raw["messages"]
    prefix = messages[:-2]
    (item,) = _review(prefix)
    assert item.summary["prior"] == [1, 2]
    messages[3], messages[4] = messages[4], messages[3]
    assert _review(messages[:-2]) == [item]
    raw["tool_calls"].reverse()
    (row,) = dispatch_comparison.audit(raw, static_checks=True)["rows"]
    assert row["issued"] == 3 and row["call"] == 1 and row["before"] == "log_target"


@pytest.mark.parametrize("events", [False, True])
@pytest.mark.parametrize("source", [0, 1])
@pytest.mark.parametrize(
    "field", ["body", "params", "status", "code", "error", "identity", "images"]
)
def test_corrupting_either_supporting_source_invalidates_only_the_retrospective_audit(
    events, source, field
):
    raw = _raw(*_inputs(events))
    before = deepcopy(raw["messages"])
    saved = raw["tool_calls"][source]["result"]
    if field == "body":
        old, new = (
            ("SuccessfulDelete", "SuccessfulCreate") if events else (_POD, _SHORT)
        )
        saved["data"] = saved["data"].replace(old, new)
    elif field == "params":
        saved["params"]["kind"] = "other"
    elif field == "status":
        saved["status"] = "error"
    elif field == "code":
        saved["return_code"] = 1
    elif field == "error":
        saved["error"] = "private"
    elif field == "identity":
        saved["tool_call_id"] = "another"
    else:
        saved["images"] = ["private"]
    assert raw["messages"] == before and _review(before[:-2])[0].summary["prior"] == [
        1,
        2,
    ]
    with pytest.raises(ValueError):
        dispatch_comparison.audit(raw, static_checks=True)


def test_future_evidence_never_changes_the_pre_dispatch_observation():
    raw = _raw([_pods()], [_logs()], [_pods([_SHORT])])
    frozen = dispatch_comparison._freeze(raw["messages"], static_checks=True)[1]
    assert frozen[2]["prior"] == [1]
    raw["messages"][-2]["content"] = json.dumps({"future": "private"})
    assert (
        dispatch_comparison._freeze(raw["messages"], static_checks=True)[1][2]
        == frozen[2]
    )

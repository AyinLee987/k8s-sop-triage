"""A self-corrected query can be useful without being machine-checkable."""

import json
from copy import deepcopy

import pytest
import service_label_replay as replay

from triage import service_decision
from triage import service_label_draft as draft

_QUERY = ".items[] | {members:[.endpoints[]? | {addresses,ready:.conditions.ready}],ports:[.ports[]? | {name,protocol,port}]}"


def _messages(choice=_QUERY, mode="aligned", name="frontend-external"):
    return replay._pending(("probe", name, 0, mode, False), choice)


def _change(messages, **updates):
    fn = messages[-1]["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps({**json.loads(fn["arguments"]), **updates})


def _check(messages):
    before = deepcopy(messages)
    result = draft.prepare(messages)
    assert messages == before
    assert (result.state == "ready") == (result.message is not None)
    assert ".items" not in repr(result) and "service-name" not in json.dumps(result.summary())
    return result


def test_readers_naturally_fixed_their_queries_but_did_not_project_the_service_label():
    report = replay.collect()
    for group in report["totals"].values():
        assert group["pairs"] == group["checked_after"] == group["proposed_extra_before"] == 9
        assert group["checked_before"] == group["proposed_extra_after"] == 0
        assert group["held"] == 81 and group["row_bytes_added"] == 379 and group["input_bytes_added"] == 459
        assert (
            group["matched"] == group["review_difference"] == group["review_partial"] == group["conflict"] == 2
        )


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize(
    "expr", [_QUERY, ".items[]|{members:[.endpoints[]|{hosts:.addresses,up:.conditions}],ports:.ports}  "]
)
def test_one_outer_field_without_inventing_omitted_selectors(compact, expr):
    messages, slices = _messages(expr)
    if compact:
        fn = messages[-1]["tool_calls"][0]["function"]
        args = json.loads(fn["arguments"])
        del args["field_selector"]
        fn["arguments"] = json.dumps(args)
    item = _check(messages)
    assert item.positions == (1,)
    revised = deepcopy(item.message)
    after = replay.actions._expr(revised, 0, expr)
    end = expr.rindex("}")
    assert after == expr[:end] + ',svc:.metadata.labels["kubernetes.io/service-name"]' + expr[end:]
    assert revised == messages[-1]
    pending = [*messages[:-1], item.message]
    assert _check(pending).message is None
    history, _ = replay._history(pending, slices)
    assert _check(history).message is None
    assert service_decision.preview(history, "frontend-external", budget=1).summary["need"] == "matched"
    slices[-1]["metadata"]["labels"]["kubernetes.io/service-name"] = "frontend"
    wrong, _ = replay._history(pending, slices)
    assert service_decision.preview(wrong, "frontend-external", budget=1).summary["need"] == "slice"


@pytest.mark.parametrize(
    "expr",
    [
        _QUERY.replace("{members:", '{service:.metadata.labels["kubernetes.io/service-name"],members:'),
        _QUERY.replace("{members:", '{tag:.metadata.labels["other"],members:'),
        _QUERY.replace("members:", "Svc:"),
        _QUERY.replace("addresses,", "svc:.addresses,"),
        _QUERY.replace("members:", "ready:"),
        _QUERY.replace("addresses,", "addresses:[.addresses[]?.ip],"),
        _QUERY.replace("addresses,", "ports:.ports,addresses,"),
        _QUERY.replace("ready:.conditions.ready", "nodeName"),
        _QUERY.replace("name,protocol,port", "port"),
        _QUERY.replace(".ports[]?", ".ports[]"),
        _QUERY.replace("|", '| select(.metadata.name=="frontend-a") |', 1),
        "[" + _QUERY + "]",
        _QUERY + " " * (4096 - len(_QUERY)),
        _QUERY + "|.",
    ],
)
def test_filters_collisions_partial_tuples_and_existing_labels_keep_their_original_request(expr):
    messages, _ = _messages(expr)
    assert _check(messages).message is None


@pytest.mark.parametrize(
    "params",
    [
        {"label_selector": "kubernetes.io/service-name=frontend"},
        {"namespace": "other"},
        {"field_selector": "metadata.name=frontend-a"},
        {"label_selector": "kubernetes.io/service-name=frontend-external,other=true"},
        {"label_selector": None},
        {"kind": "endpoints"},
    ],
)
def test_no_retargeting(params):
    messages, _ = _messages()
    _change(messages, **params)
    assert _check(messages).message is None


@pytest.mark.parametrize("mode", ["selector", "service_target"])
def test_already_actionable_service_stays_alone(mode):
    messages, _ = _messages(mode=mode)
    assert _check(messages).message is None


def test_block_unknown_error_unpaired_or_paused_calls_and_multiple_retries():
    messages, _ = _messages()
    for index in (1, 2):
        broken = deepcopy(messages)
        broken[index]["content"] = broken[index]["content"][:-1]
        assert _check(broken).message is None
    broken = deepcopy(messages)
    broken[2]["content"] = broken[2]["content"].replace("Cannot index", "Unknown")
    assert _check(broken).message is None
    assert _check([messages[-1]]).message is None
    assert _check([*messages[:-1], {**messages[-1], "pending_approval": True}]).message is None
    clone = deepcopy(messages[-1]["tool_calls"][0])
    messages[-1]["tool_calls"].append({**clone, "id": "other"})
    assert _check(messages).message is None

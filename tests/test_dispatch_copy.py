"""A pending call list may also be referenced by metadata in an in-memory assistant message."""

import json
from copy import deepcopy

import pytest
from test_dispatch_draft_mixed import _mixed

from scripts.dispatch_order_controls import _fixture
from triage import dispatch_draft, dispatch_review, holmes_io


@pytest.mark.parametrize("kind", ["jq", "table"])
def test_metadata_sharing_a_call_list_survives_edits_in_the_private_copy(kind):
    source = _fixture(kind, "different_broken")
    batch = source["tool_calls"]
    source["metadata"] = {"prior": batch, "one": batch[0], "details": batch[1]["function"]}
    pristine = deepcopy(source)
    draft = dispatch_draft.prepare([source], static_checks=True)
    assert draft.state == "ready" and draft.positions == (1, 2)
    assert list(draft.message) == list(source)
    assert draft.message["tool_calls"] == _fixture(kind, "different_repaired")["tool_calls"]
    assert holmes_io._same_json(draft.message["metadata"], pristine["metadata"])
    draft.message["tool_calls"][0]["function"]["arguments"] = "private-overwrite"
    draft.message["tool_calls"].clear()
    assert holmes_io._same_json(draft.message["metadata"], pristine["metadata"])
    assert source == pristine


@pytest.mark.parametrize("restricted", [False, True])
def test_same_behavior_for_a_shared_tree_and_its_json_round_trip(restricted):
    messages, _ = _mixed()
    pending = messages[-1]
    pending["metadata"] = [{"saved": pending["tool_calls"]}, {"other": [1, False, None]}]
    plain = json.loads(json.dumps(messages))
    expected = dispatch_draft.prepare(plain, projections_only=restricted)
    actual = dispatch_draft.prepare(messages, projections_only=restricted)
    assert actual == expected and actual.state == "ready"
    assert holmes_io._same_json(messages, plain)
    assert actual.message["metadata"] == pending["metadata"]


@pytest.mark.parametrize(
    "change", ["id", "tool", "index", "content", "metadata", "arguments", "value", "selected_bytes"]
)
def test_recheck_the_entire_output_even_when_the_planner_cannot_see_a_mutation(monkeypatch, change):
    messages, _ = _mixed()
    messages[-1]["metadata"] = {"value": 1}
    pristine = deepcopy(messages)
    real = dispatch_review.plan

    def tamper(prefix, **kwargs):
        review = real(prefix, **kwargs)
        last = prefix[-1]
        if last is not messages[-1]:
            calls = last["tool_calls"]
            if change == "id":
                calls[1]["id"] = "private-other"
            elif change == "tool":
                calls[1]["function"]["name"] = "other"
            elif change == "index":
                # Python considers False == 0.
                calls[0]["index"] = False
            elif change == "content":
                last["content"] = "other"
            elif change == "metadata":
                last["metadata"]["value"] = 1.0
            elif change == "arguments":
                calls[0]["function"]["arguments"] += " "
            elif change == "selected_bytes":
                calls[1]["function"]["arguments"] += " "
            else:
                calls[1]["function"]["arguments"] = messages[-1]["tool_calls"][1]["function"]["arguments"]
        return review

    monkeypatch.setattr(dispatch_review, "plan", tamper)
    assert dispatch_draft.prepare(messages) == dispatch_draft.Draft("held")
    assert messages == pristine


@pytest.mark.parametrize(
    "path,key",
    [
        ("assistant", "function_call"),
        ("assistant", "custom"),
        ("assistant", "tool_call_id"),
        ("assistant", "params"),
        ("assistant", "result"),
        ("assistant", "arguments"),
        ("assistant", "function"),
        ("call", "function_call"),
        ("call", "custom"),
        ("function", "function_call"),
        ("function", "custom"),
        ("function", "function"),
    ],
)
def test_other_sources_of_executable_arguments_do_not_get_carried_along(path, key):
    messages, _ = _mixed()
    assistant = messages[-1]
    call = assistant["tool_calls"][0]
    obj = {"assistant": assistant, "call": call, "function": call["function"]}[path]
    obj[key] = None
    assert dispatch_draft.prepare(messages).state == "ready"
    obj[key] = {"name": "private-alternate", "arguments": "private-content"}
    assert dispatch_review.plan(messages) == dispatch_review.Review("invalid")
    assert dispatch_draft.prepare(messages) == dispatch_draft.Draft("invalid")

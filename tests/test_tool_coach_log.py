"""Synthetic prefixes for log advice. Never provide a saved tool call, future retry or report."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import ERR, FIXED, SECRET, broken, trace

from triage import tool_coach

_TOOL = "fetch_pod_logs"


def _pair(arguments=None, cid="private-id"):
    request, reply, _ = trace(arguments, later=[])["messages"]
    request["tool_calls"][0]["id"] = reply["tool_call_id"] = cid
    reply["content"] = reply["content"].replace('"0"', json.dumps(cid))
    return request, reply


def _advice(*prefix):
    messages = list(prefix)
    before = deepcopy(messages)
    advice = tool_coach.advise(messages)
    assert messages == before
    assert isinstance(advice, tuple)
    public = repr(advice) + json.dumps([item.summary for item in advice], ensure_ascii=False, allow_nan=False)
    public += "".join(tool_coach.describe(item) for item in advice)
    for private in (SECRET, "private-id", "private-skip", "shippingservice-x", "boutique", "2025-", ERR):
        assert private not in public
    return advice


def _expect(item, field, *, issued=1, turn=1, visible=2, missing=False):
    expected = {
        "issued": issued,
        "turn": turn,
        "visible_from": visible,
        "code": "log_missing_value" if missing else "log_unquoted",
        "action": "manual" if missing else "preview",
        "field": field,
        "edits": [] if missing else ["quote_value"],
    }
    assert {key: item.summary[key] for key in expected} == expected
    description = tool_coach.describe(item)
    assert field in description and ("核实" if missing else "双引号") in description
    if missing:
        assert item.params is None


@pytest.mark.parametrize("field", ["filter", "exclude_filter", "start_time", "end_time"])
def test_preview_corrects_only_the_unquoted_string_from_the_visible_request(field):
    params = {**FIXED, "exclude_filter": "private-skip"}
    request, reply = _pair(broken(params, field))
    assert "name" not in reply
    [advice] = _advice(request, reply)
    _expect(advice, field)
    assert advice.params == params


@pytest.mark.parametrize("field", ["filter", "exclude_filter"])
def test_missing_value_is_a_manual_question_without_an_invented_filter(field):
    params = {**FIXED, "exclude_filter": "private-skip"}
    request, reply = _pair(broken(params, field, replacement=" \n\t"))
    reply.update(name=_TOOL, status="error", error=ERR)
    [advice] = _advice(request, reply)
    _expect(advice, field, missing=True)


def test_bind_parallel_reversed_replies_by_id_and_number_all_issued_requests():
    first, earlier = _pair(json.dumps(FIXED), "private-id-a")
    earlier["content"] = "ordinary output"
    current, quoted = _pair(cid="private-id-b")
    peer, missing = _pair(broken(replacement=""), "private-id-c")
    current["tool_calls"].extend(peer["tool_calls"])
    items = _advice(first, earlier, current, missing, quoted)
    assert len(items) == 2
    by_number = {a.summary["issued"]: a for a in items}
    _expect(by_number[2], "filter", issued=2, turn=2, visible=3)
    assert by_number[2].params == FIXED
    _expect(by_number[3], "filter", issued=3, turn=2, visible=3, missing=True)


def test_delayed_arrival_keeps_the_original_issue_turn_and_does_not_repeat_earlier_advice():
    first, late = _pair()
    second, immediate = _pair(broken(replacement=""), "private-id-b")
    [advice] = _advice(first, second, immediate)
    _expect(advice, "filter", issued=2, turn=2, visible=3, missing=True)
    next_turn = {"role": "assistant", "content": SECRET}
    [delayed] = _advice(first, second, immediate, next_turn, late)
    _expect(delayed, "filter", visible=4)
    assert delayed.params == FIXED


def test_only_new_replies_can_trigger_advice():
    request, reply = _pair()
    next_request, success = _pair(json.dumps(FIXED), "private-id-b")
    success.update(content="ordinary output", name=_TOOL, status="success")
    assert _advice(request) == ()
    assert _advice(request, reply, next_request) == ()
    assert _advice(request, reply, next_request, success) == ()


def test_a_corrupt_parallel_reply_neither_suppresses_nor_supplies_the_other_advice():
    request, invalid = _pair()
    peer, good = _pair(broken(replacement=""), "private-id-b")
    request["tool_calls"].extend(peer["tool_calls"])
    invalid["content"] = invalid["content"].replace("private-id", "private-id-b")
    [advice] = _advice(request, good, invalid)
    _expect(advice, "filter", issued=2, missing=True)


@pytest.mark.parametrize(
    "patch",
    [
        {"images": [SECRET]},
        {"data": SECRET},
        {"name": "kubernetes_jq_query"},
        {"status": "success"},
        {"error": "another error"},
        {"return_code": False},
    ],
)
def test_conflicting_visible_metadata_cannot_trigger_a_log_edit(patch):
    request, reply = _pair()
    reply.update(patch)
    assert _advice(request, reply) == ()


@pytest.mark.parametrize("damage", ["bare", "wrong_tool", "wrong_id", "extra_text", "duplicate_key"])
def test_only_one_complete_tool_identity_and_exact_error_are_accepted(damage):
    request, reply = _pair()
    reply["name"] = _TOOL
    if damage == "bare":
        reply["content"] = ERR + ":\n\n"
    elif damage == "wrong_tool":
        reply["content"] = reply["content"].replace(_TOOL, "other")
    elif damage == "wrong_id":
        reply["content"] = reply["content"].replace("private-id", "private-id-b")
    elif damage == "extra_text":
        reply["content"] += SECRET
    else:
        reply["content"] = reply["content"].replace('{"tool_name"', '{"tool_name":"other","tool_name"')
    assert _advice(request, reply) == ()


@pytest.mark.parametrize(
    "arguments", [json.dumps(FIXED), broken(replacement="undefined"), broken(replacement="foo.*")]
)
def test_namespace_error_alone_does_not_justify_quoting_a_value(arguments):
    assert _advice(*_pair(arguments)) == ()


@pytest.mark.parametrize("problem", ["duplicate_request", "duplicate_reply", "orphan_reply"])
def test_one_valid_error_does_not_rescue_an_ambiguous_prefix(problem):
    request, reply = _pair()
    if problem == "duplicate_request":
        request["tool_calls"].append(deepcopy(request["tool_calls"][0]))
        prefix = [request, reply]
    elif problem == "duplicate_reply":
        prefix = [request, reply, deepcopy(reply)]
    else:
        prefix = [request, reply, {**reply, "tool_call_id": "private-id-b"}]
    assert _advice(*prefix) == ()

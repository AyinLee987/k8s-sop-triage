"""Check opt-in feedback receipts without Holmes, network access or archived records."""

import json
from copy import deepcopy

import pytest
from test_cart_adapter_guards import ToolCallResult
from test_cart_exclusion_retry import sample
from test_cart_feedback import Call
from test_cart_feedback_retry import _history
from test_cart_reply_guards import _page, _pair

from scripts import cart_history_repro as experiment
from triage import cart_experiment as verify
from triage import cart_feedback as feedback
from triage import tool_evidence

MODE = feedback.MODE
INVALID = ("invalid_cart_feedback", None)
UNEXPECTED = ("unexpected_cart_feedback_mode", None)


def tagged(*pages):
    raw = _history(*(pages or [sample()]))
    raw.update({verify.MODE: MODE, "prompt_version": "v4"})
    for i, call in enumerate(raw["tool_calls"]):
        request = raw["messages"][2 * i]["tool_calls"][0]
        trial = feedback.trial(request, Call(call), retry=True)
        assert trial
        raw["messages"][2 * i + 1].update(trial[1])
    return raw


def test_only_a_verified_header_disappears_and_the_raw_receipt_is_untouched():
    data = tagged()
    saved = deepcopy(data)
    before, after = data["messages"][:2]
    result, changed = verify.visible(before["tool_calls"][0], after)
    assert result == _history(sample())["messages"][1] and changed
    assert verify.check(data, MODE) == (None, 1) and data == saved
    assert verify.check(data, None) == UNEXPECTED


@pytest.mark.parametrize("alias", ["messages", "conversation_history", "both"])
@pytest.mark.parametrize("parallel", [False, True])
def test_count_by_request_not_archive_order_or_history_alias(alias, parallel):
    raw = tagged(sample(), _page(*_pair()))
    raw["tool_calls"].reverse()
    if parallel:
        one, a, two, b, final = raw["messages"]
        one["tool_calls"].extend(two["tool_calls"])
        raw.update(messages=[one, b, a, final], num_llm_calls=2)
    if alias != "messages":
        raw["conversation_history"] = deepcopy(raw["messages"])
        if alias != "both":
            del raw["messages"]
    assert verify.check(raw, MODE) == (None, 2)
    del raw[verify.MODE]
    assert verify.check(raw, None) == UNEXPECTED


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "extra",
        "duplicate",
        "wrong",
        "wrong_page",
        "bare",
        "no_id",
        "name",
        "status",
        "bad_return",
        "missing_data",
        "body",
        "missing_params",
        "parameters",
        "client_error",
        "images",
        "lost_call",
        "lost_reply",
        "request",
        "compacted",
        "turns",
        "alias",
        "early",
        "clipped",
        "repeat",
        "lost_history",
    ],
)
def test_a_damaged_delivery_cannot_become_a_clean_zero(damage):
    raw = tagged()
    reply = raw["messages"][1]
    result = raw["tool_calls"][0]["result"]
    key = json.dumps(feedback.KEY)
    if damage == "missing":
        reply["content"] = _history(sample())["messages"][1]["content"]
    elif damage in ("extra", "duplicate"):
        other = key if damage == "duplicate" else '"unrelated"'
        reply["content"] = reply["content"].replace(key, other + ':"bad",' + key)
    elif damage == "wrong":
        reply["content"] = reply["content"].replace(feedback._HINTS["ping"], "unknown")
    elif damage == "wrong_page":
        reply["content"] = reply["content"].replace(feedback._HINTS["ping"], feedback._HINTS["unpaired"])
    elif damage == "bare":
        reply["content"] = result["data"]
    elif damage == "no_id":
        del reply["tool_call_id"]
    elif damage == "name":
        del reply["name"]
    elif damage == "status":
        reply["status"] = "error"
    elif damage == "bad_return":
        reply["return_code"] = False
    elif damage == "missing_data":
        del result["data"]
    elif damage == "body":
        result["data"] += " "
    elif damage == "missing_params":
        del result["params"]
    elif damage == "parameters":
        result["params"]["limit"] = 4
    elif damage == "client_error":
        result["status"] = "error"
    elif damage == "images":
        result["images"] = ["fake"]
    elif damage == "lost_call":
        raw["tool_calls"] = []
    elif damage == "lost_reply":
        raw["messages"].pop(1)
    elif damage == "request":
        raw["messages"][0]["tool_calls"][0]["function"]["arguments"] = "{}"
    elif damage == "compacted":
        raw["num_compactions"] = 1
    elif damage == "turns":
        raw["num_llm_calls"] = True
    elif damage == "alias":
        raw["conversation_history"] = deepcopy(raw["messages"])
        raw["conversation_history"][1]["content"] += " "
    elif damage == "early":
        raw["messages"][:2] = reversed(raw["messages"][:2])
    elif damage == "clipped":
        reply["content"] = reply["content"][:-20]
    elif damage == "repeat":
        raw["messages"].insert(1, deepcopy(reply))
    else:
        del raw["messages"]
    assert verify.check(raw, MODE) == INVALID


@pytest.mark.parametrize(
    "patch",
    [
        {verify.COUNT: 1},
        {verify.MODE: None},
        {"log_feedback_mode": None},
        {"endpoint_hint_count": 0},
        {"endpoint_feedback_mode": "other"},
    ],
)
def test_reject_mixed_experiments_and_self_declared_counts(patch):
    assert verify.check({**tagged(), **patch}, MODE) == UNEXPECTED


def test_a_valid_no_hint_history_can_be_distinguished_from_absent_data():
    raw = _history(_page("plain text"))
    raw.update({verify.MODE: MODE, "prompt_version": "v4"})
    assert verify.check(raw, MODE) == (None, 0)
    assert verify.check({**raw, "prompt_version": "v3"}, MODE) == ("unexpected_prompt_version", None)
    final = raw["messages"][-1]
    raw["messages"] = [final]
    raw["tool_calls"] = []
    raw["num_llm_calls"] = 1
    assert verify.check(raw, MODE) == (None, 0)
    del raw["messages"]
    assert verify.check(raw, MODE) == INVALID


@pytest.mark.parametrize("where", ["body", "argument"])
def test_field_names_in_text_or_arguments_are_not_markers(where):
    raw = _history(sample())
    content = raw["messages"][1]["content"]
    literal = json.dumps({feedback.KEY: "not metadata"})
    raw["messages"][1]["content"] = (
        content + literal
        if where == "body"
        else tool_evidence._ECHO + literal + tool_evidence._END + tool_evidence._META + "{}"
    )
    assert not verify.marked(raw) and verify.check(raw, None) == (None, None)


@pytest.mark.parametrize(
    "patch",
    [
        {verify.COUNT: False},
        {verify.COUNT: -1},
        {verify.COUNT: 2},
        {"tool_calls": True},
        {"prompt_version": "v3"},
        {verify.MODE: "other"},
        {"log_feedback_mode": "active"},
        {"error": "failed"},
    ],
)
def test_index_must_match_the_actual_feedback_policy(patch):
    row = {verify.COUNT: 1, verify.MODE: MODE, "prompt_version": "v4", "tool_calls": 1}
    verify.check_index(row, MODE)
    verify.check_index({verify.MODE: MODE, "error": "failed"}, MODE)
    with pytest.raises(SystemExit):
        verify.check_index({**row, **patch}, MODE)
    with pytest.raises(SystemExit):
        verify.check_index(row, None)


def test_offline_runner_rejects_every_bad_copy_without_dispatching():
    class Recorded(ToolCallResult):
        @classmethod
        def model_validate(cls, saved):
            from types import SimpleNamespace

            fields = deepcopy(saved["result"])
            fields["status"] = SimpleNamespace(value=fields.pop("status"))
            fields.update(return_code=0, error=None, images=[])
            return cls(saved["tool_name"], saved["tool_call_id"], SimpleNamespace(**fields))

    raw = _history(sample(), _page(*_pair()))
    raw["prompt_version"] = "v4"
    snapshot = deepcopy(raw)
    replay, stats = experiment.audit(raw, Recorded)
    assert stats == {
        "messages": 2,
        "hints": 2,
        "restored": 2,
        "rejected": {"omitted": 2, "duplicate": 2, "extra": 2, "substituted": 2},
    }
    assert raw == snapshot and verify.check(replay, MODE) == (None, 2)
    with pytest.raises(ValueError):
        experiment.audit(replay, Recorded)

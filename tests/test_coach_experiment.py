"""Recompute coach exposure from synthetic v4 messages; never read or dispatch a real investigation."""

import json
from copy import deepcopy

import pytest
from test_coach_feedback import _log, _tag
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_log_arguments import ERR
from test_query_comparison import KIND, MISSING, entry
from test_table_columns import _service
from test_tool_localization_query import _raw

from triage import coach_experiment as verify
from triage import coach_feedback as feedback
from triage import holmes_io, tool_evidence

MODE = "tool-errors-v1"
KEY = "coach_feedback_mode"
COUNT = "coach_hint_count"


def _plain():
    """The first batch issues table, jq and log requests. Replies arrive in the opposite order."""
    raw = _raw([_service(), query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    log_request, log_reply = _log()
    raw["messages"][2]["tool_calls"].append(log_request)
    raw["messages"].insert(3, log_reply)
    raw["tool_calls"].insert(
        2,
        {
            "tool_call_id": log_request["id"],
            "tool_name": "fetch_pod_logs",
            "result": {"status": "error", "params": {}, "error": ERR, "data": ""},
        },
    )
    return raw


def tagged():
    raw = _plain()
    raw[KEY] = MODE
    requests = {r["id"]: r for r in raw["messages"][2]["tool_calls"]}
    for reply in raw["messages"][3:6]:
        note = feedback.hint(requests[reply["tool_call_id"]], reply)
        assert note
        reply.update(_tag(reply, note))
    return raw


def _reject(raw, mode=MODE):
    before = deepcopy(raw)
    error, count = verify.check(raw, mode)
    assert error and count is None and raw == before


@pytest.mark.parametrize("alias", ["messages", "conversation_history", "both"])
def test_parallel_replies_are_bound_to_requests_across_archive_order_and_history_aliases(alias):
    assert (verify.MODE, verify.COUNT, feedback.MODE) == (KEY, COUNT, MODE)
    raw = tagged()
    raw["tool_calls"].reverse()
    if alias != "messages":
        raw["conversation_history"] = deepcopy(raw["messages"])
        if alias == "conversation_history":
            del raw["messages"]
    original = deepcopy(raw)
    assert verify.marked(raw)
    assert verify.check(raw, MODE) == (None, 3)
    assert holmes_io.evidence_history(raw) == _plain()["messages"]
    assert feedback.KEY in json.dumps(holmes_io.history(raw))
    assert original == raw
    _reject(raw, None)
    del raw[KEY]
    assert verify.marked(raw)
    _reject(raw, None)
    _reject(raw)


@pytest.mark.parametrize("slot", [3, 4, 5], ids=["log", "jq", "table"])
@pytest.mark.parametrize("damage", ["omitted", "substituted"])
def test_only_the_bad_reply_loses_its_body_even_when_the_batch_cannot_be_counted(slot, damage):
    raw = tagged()
    plain = _plain()["messages"]
    if damage == "omitted":
        raw["messages"][slot] = deepcopy(plain[slot])
    else:
        requests = {r["id"]: r for r in plain[2]["tool_calls"]}
        other = plain[3 if slot != 3 else 4]
        value = feedback.hint(requests[other["tool_call_id"]], other)
        raw["messages"][slot] = _tag(plain[slot], value)
    _reject(raw)
    before = deepcopy(raw)
    shown = holmes_io.evidence_history(raw)
    expected = deepcopy(plain)
    expected[slot]["content"] = tool_evidence._META
    assert shown == expected
    assert before == raw


def test_marker_in_only_the_second_history_is_not_lost_by_selecting_the_first():
    raw = _plain()
    assert not verify.marked(raw) and verify.check(raw, None) == (None, None)
    raw["conversation_history"] = tagged()["messages"]
    assert verify.marked(raw)
    _reject(raw, None)
    raw[KEY] = MODE
    _reject(raw)
    assert holmes_io.evidence_history(raw) is None


@pytest.mark.parametrize("no_tools", [False, True])
def test_complete_untagged_ineligible_run_is_an_observed_zero(no_tools):
    raw = _raw([query(ADDRESS, OK)])
    raw[KEY] = MODE
    if no_tools:
        raw["messages"] = [raw["messages"][-1]]
        raw.update(tool_calls=[], num_llm_calls=1)
    assert verify.check(raw, MODE) == (None, 0)
    assert holmes_io.evidence_history(raw) == raw["messages"]
    del raw["messages"]
    _reject(raw)


def test_lookalike_inside_an_unmarked_result_never_creates_an_assignment():
    marker = tool_evidence._META + json.dumps({feedback.KEY: "ordinary string"})
    raw = _raw([query(ADDRESS, [{"ready": [marker]}])])
    assert not verify.marked(raw) and verify.check(raw, None) == (None, None)
    raw[KEY] = MODE
    assert verify.check(raw, MODE) == (None, 0)


@pytest.mark.parametrize(
    "patch",
    [
        {COUNT: 3},
        {KEY: "other"},
        {"prompt_version": "v3"},
        {"num_compactions": 1},
        {"num_llm_calls": True},
        {"log_feedback_mode": None},
        {"endpoint_feedback_mode": "other"},
        {"cart_hint_count": 0},
    ],
)
def test_no_self_declared_count_mixed_experiment_unknown_version_or_compressed_history(patch):
    _reject(tagged() | patch)


@pytest.mark.parametrize(
    "damage",
    [
        "missing_reply",
        "duplicate_archive",
        "wrong_tool",
        "orphan",
        "early",
        "request",
        "jq_archive",
        "log_archive",
        "params",
        "images",
        "alias",
        "missing_final",
    ],
)
def test_identity_chronology_and_independent_archive_checks_are_all_required(damage):
    raw = tagged()
    messages, calls = raw["messages"], raw["tool_calls"]
    if damage == "missing_reply":
        messages.pop(5)
    elif damage == "duplicate_archive":
        calls.append(deepcopy(calls[0]))
    elif damage == "wrong_tool":
        calls[0]["tool_name"] = calls[1]["tool_name"]
    elif damage == "orphan":
        messages[4]["tool_call_id"] = "unknown"
    elif damage == "early":
        messages[2], messages[3] = messages[3], messages[2]
    elif damage == "request":
        messages[2]["tool_calls"][1]["function"]["arguments"] = "{}"
    elif damage == "jq_archive":
        calls[1]["result"]["data"] += " "
    elif damage == "log_archive":
        calls[2]["result"]["error"] = "unrelated error"
    elif damage == "params":
        calls[0]["result"]["params"]["field_selector"] = "other"
    elif damage == "images":
        calls[1]["result"]["images"] = ["synthetic image"]
    elif damage == "alias":
        raw["conversation_history"] = deepcopy(messages)
        raw["conversation_history"][4]["content"] += " "
    elif damage == "missing_final":
        messages.pop()
    _reject(raw)


def test_receipt_validation_does_not_rewrite_visible_evidence_with_a_future_archive():
    raw = tagged()
    raw["tool_calls"][1]["result"]["data"] = "unrelated archive"
    _reject(raw)
    assert holmes_io.evidence_history(raw) == _plain()["messages"]


def test_index_requires_a_bounded_verified_count_and_the_same_experiment():
    valid = {KEY: MODE, COUNT: 3, "tool_calls": 4, "prompt_version": "v4"}
    verify.check_index(valid, MODE)
    verify.check_index({**valid, COUNT: 0}, MODE)
    verify.check_index({KEY: MODE, "error": "synthetic failure"}, MODE)
    with pytest.raises(SystemExit):
        verify.check_index(valid, None)
    for patch in (
        {COUNT: -1},
        {COUNT: True},
        {COUNT: 5},
        {"tool_calls": False},
        {KEY: "other"},
        {"prompt_version": "v3"},
        {"endpoint_hint_count": 0},
        {"cart_feedback_mode": "other"},
        {"error": "failed"},
    ):
        with pytest.raises(SystemExit):
            verify.check_index(valid | patch, MODE)


def _empty_kind(kind="jq"):
    """Simulate a parse failure before resource resolution. No query arguments were echoed."""
    raw = _raw([entry(kind, error=KIND if kind == "jq" else MISSING)])
    raw[KEY] = MODE
    req = raw["messages"][2]["tool_calls"][0]
    req["function"]["arguments"] = '{"kind":'
    call = raw["tool_calls"][0]
    result = call["result"]
    result["params"] = {}
    payload = json.loads(result["data"])
    payload["scope"] = (
        None if kind == "jq" else dict.fromkeys(("namespace", "field_selector", "label_selector"))
    )
    if kind == "table":
        payload["header"] = None
    else:
        payload["total_items_processed"] = 0
    result["data"] = json.dumps(payload)
    meta = {k: call[k] for k in ("tool_name", "tool_call_id")}
    raw["messages"][3]["content"] = tool_evidence._META + json.dumps(meta) + result["data"]
    return raw


@pytest.mark.parametrize("kind", ["jq", "table"])
def test_unresolved_kind_with_invalid_request_and_empty_parameters_is_only_a_zero(kind):
    raw = _empty_kind(kind)
    before = deepcopy(raw)
    assert verify.check(raw, MODE) == (None, 0)
    assert holmes_io.evidence_history(raw) == before["messages"] and raw == before


@pytest.mark.parametrize("change", ["parsed", "resolved", "other_error", "mismatch", "tagged", "competing"])
def test_an_empty_parameter_receipt_is_only_for_a_verified_unresolved_kind(change):
    raw = _empty_kind()
    request = raw["messages"][2]["tool_calls"][0]
    reply = raw["messages"][3]
    result = raw["tool_calls"][0]["result"]
    if change == "parsed":
        request["function"]["arguments"] = "{}"
    elif change == "resolved":
        result["params"] = {"kind": "pods"}
    elif change == "other_error":
        reply["content"] = reply["content"].replace(KIND, "other")
        result["data"] = result["data"].replace(KIND, "other")
    elif change == "mismatch":
        result["data"] += " "
    elif change == "tagged":
        reply.update(_tag(reply, "foreign"))
    elif change == "competing":
        reply["data"] = "unexpected body"
    _reject(raw)


@pytest.mark.parametrize("where", ["root", "client", "result"])
def test_a_client_side_hint_is_not_a_model_visible_receipt(where):
    raw = _raw([query(ADDRESS, OK)])
    assert verify.check(raw | {KEY: MODE}, MODE) == (None, 0)
    call = raw["tool_calls"][0]
    target = {"root": raw, "client": call, "result": call["result"]}[where]
    target[feedback.KEY] = "unexpected"
    assert verify.marked(raw)
    _reject(raw, None)
    raw[KEY] = MODE
    _reject(raw)


def test_unsupported_tool_cannot_reuse_a_bound_query_hint():
    raw = _raw([query(IP, err=BAD_IP)])
    raw[KEY] = MODE
    request = raw["messages"][2]["tool_calls"][0]
    reply = raw["messages"][3]
    note = feedback.hint(request, reply)
    assert note
    name = reply["name"]
    request["function"]["name"] = reply["name"] = raw["tool_calls"][0]["tool_name"] = "other_tool"
    reply["content"] = reply["content"].replace(name, "other_tool", 1)
    assert verify.check(raw, MODE) == (None, 0)
    reply.update(_tag(reply, note))
    _reject(raw)
    assert holmes_io.evidence_history(raw)[3]["content"] == tool_evidence._META

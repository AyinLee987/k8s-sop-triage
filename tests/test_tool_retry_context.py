"""Visible-only repeat checks with synthetic parallel and delayed requests."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_query_arguments_history import _control
from test_query_comparison import SELECTOR
from test_table_columns import _REPAIRED, _service, _table
from test_tool_coach_arguments import _prefix as args_prefix
from test_tool_coach_log import _pair
from test_tool_coach_query import _prefix

from triage import tool_retry_context as retry
from triage import tool_review_card as card


def _check(messages):
    original = deepcopy(messages)
    data = retry.plan(messages)
    assert messages == original
    assert data and data["version"] == 1
    text = json.dumps(data)
    for token in (
        "private",
        "boutique",
        "tool_call",
        "secret",
        "params",
        "arguments",
        "response_body",
        "SYNTH",
        "shippingservice",
        ".metadata",
        ".spec",
        "query_id",
    ):
        assert token not in text
    return data["issues"]


def _one(messages):
    (row,) = _check(messages)
    return row


def test_same_fresh_diagnostic_can_follow_a_completed_or_pending_candidate():
    prior = _table("services", _REPAIRED, count=1)
    messages = _prefix([prior], [_service()])
    now = _prefix([_service()])
    pending = [*messages[:3], *messages[4:]]
    assert card.card(now) == card.card(pending) == card.card(messages)
    assert _one(now)["route"] == "review_preview"
    held = _one(pending)
    assert held["prior"] == {"pending": 1} and held["route"] == "wait"
    for history in (messages, [*pending, messages[3]]):
        row = _one(history)
        assert row["prior"] == {"nonempty": 1} and row["route"] == "inspect_reply"


@pytest.mark.parametrize("state", ["empty", "diagnostic", "unverified", "pending", "nonempty"])
def test_sibling_in_the_same_batch_is_visible_before_another_response(state):
    other = _table(
        "services", _REPAIRED, count=int(state == "nonempty"), error=SELECTOR if state == "diagnostic" else None
    )
    messages = _prefix([other, _service()])
    if state == "pending":
        del messages[-1]  # replies are in reverse request order
    if state == "unverified":
        messages[-1]["return_code"] = 1
    row = _one(messages)
    assert row["prior"] == {state: 1}
    assert row["route"] == ("wait" if state == "pending" else "inspect_reply")


def test_already_issued_bare_argument_fix_uses_same_request_object_not_lossy_backend_defaults():
    messages = args_prefix([_control("jq")], ["jq"])
    row = _one(messages)
    assert row["already_requested"] is True
    assert row["route"] == "inspect_reply" and sum(row["prior"].values()) == 1
    pending = _one([*messages[:3], *messages[4:]])
    assert pending["route"] == "wait" and pending["prior"] == {"pending": 1}
    messages[3]["status"] = "error"
    assert _one(messages)["prior"] == {"unverified": 1}


def test_equivalent_whitespace_is_only_a_collision_check_not_an_observation():
    messages = _prefix([query(ADDRESS)], [query(IP, err=BAD_IP)])
    assert _one(messages)["prior"] == {"empty": 1}
    fn = messages[2]["tool_calls"][0]["function"]
    original = json.loads(fn["arguments"])
    for altered in (
        {**original, "jq_expr": ADDRESS.replace(" | ", "|")},
        {k: v for k, v in original.items() if k != "field_selector"},
    ):
        fn["arguments"] = json.dumps(altered)
        row = _one(messages)
        assert row["route"] == "compare_requests" and row["prior"] == {"near": 1}
    fn["arguments"] = json.dumps({**original, "label_selector": "other"})
    assert _one(messages)["route"] == "review_preview"


@pytest.mark.parametrize("damage", ["alias", "arguments", "reply_alias", "name", "status"])
def test_ambiguous_request_and_response_cannot_become_positive_data(damage):
    messages = _prefix([_table("services", _REPAIRED, count=2)], [_service()])
    earlier = messages[2]["tool_calls"][0]
    if damage == "alias":
        earlier["params"] = {"text": "ambiguous"}
    elif damage == "arguments":
        earlier["function"]["arguments"] = "{"
    elif damage == "reply_alias":
        messages[3]["data"] = "other"
    elif damage == "name":
        messages[3]["name"] = "other"
    else:
        messages[3]["status"] = "error"
    expected = "uncertain" if damage in ("alias", "arguments") else "unverified"
    assert _one(messages)["prior"] == {expected: 1}


def test_duplicate_previews_are_not_mistaken_for_matching_issued_queries():
    rows = _check(_prefix([_service(), _service()]))
    assert len(rows) == 2
    assert all(r["shared"] and not r["prior"] and r["route"] == "compare_previews" for r in rows)


def test_filter_check_does_not_disappear_when_the_queue_also_has_a_pending_request():
    filtered = _service(pattern="private-pattern")
    assert _one(_prefix([filtered]))["route"] == "check_filter"
    messages = _prefix([_table("services", _REPAIRED, pattern="private-pattern"), filtered])
    row = _one(messages[:-1])
    assert row["route"] == "wait" and row["text_filter"] is True


def test_unverified_log_clock_on_a_different_named_pod_does_not_block_this_preview():
    req, reply = _pair()
    params = card._items([req, reply])[0][0].params
    assert params

    def prefix(pod):
        stub = deepcopy(req)
        other = stub["tool_calls"][0]
        other["id"] = "parallel"
        other["function"]["arguments"] = json.dumps({**params, "pod_name": pod, "start_time": "invalid"})
        return [stub, req, reply]

    assert _one(prefix("different-abc"))["prior"] == {}
    assert _one(prefix(params["pod_name"]))["prior"] == {"uncertain": 1}
    assert _one(prefix("*"))["prior"] == {"uncertain": 1}


def test_verified_bad_arguments_for_a_different_resource_do_not_match_a_jq_retry():
    bad = args_prefix(["jq"])
    later = _prefix([query(IP, err=BAD_IP)])[2:]
    old_id = later[0]["tool_calls"][0]["id"]
    later[0]["tool_calls"][0]["id"] = later[1]["tool_call_id"] = "other-id"
    later[1]["content"] = later[1]["content"].replace(json.dumps(old_id), '"other-id"')
    assert _one([*bad, *later])["prior"] == {}
    assert _one([*bad[:-1], *later])["prior"] == {"uncertain": 1}

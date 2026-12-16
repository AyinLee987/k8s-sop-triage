"""Blind replay at dispatch time, using only synthetic messages and opaque call numbers."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, history, query
from test_query_comparison import entry
from test_query_visibility import ERRORS, PRIVATE
from test_trajectory_cost import SECRET

from triage import endpoint_retry, holmes_io


def _messages(*rounds):
    raw = history(*rounds)
    messages = holmes_io.history(raw)
    indices = {c["tool_call_id"]: i for i, c in enumerate(raw["tool_calls"], 1)}
    # The synthetic transcript reverses parallel responses. Echo the actual request by ID.
    params = {r["id"]: r["function"]["arguments"] for m in messages for r in m.get("tool_calls", [])}
    for msg in messages:
        if msg["role"] == "tool":
            cid = msg["tool_call_id"]
            meta = {"tool_call_id": cid, "tool_name": msg["name"]}
            msg["content"] = (
                f"Params used for the tool call: {params[cid]}. The tool call output follows on the next line.\n"
                f"tool_call_metadata={json.dumps(meta)}\n{msg['content']}"
            )
    return messages, indices


def _decisions(messages, indices):
    before = deepcopy((messages, indices))
    result = endpoint_retry.scan(messages, indices)
    assert before == (messages, indices)
    assert isinstance(result["observations"], list)
    decisions = result["decisions"]
    exported = json.dumps(result, ensure_ascii=False)
    for token in (SECRET, PRIVATE, "Cannot index", "jq_expr", ".items", "boutique"):
        assert token not in exported
    for key in ("visible_from", "stderr"):
        assert key not in json.dumps(decisions)
    return decisions


def _bad():
    return query(IP, err=BAD_IP)


def test_each_dispatch_matches_the_prefix_ending_before_its_own_reply():
    messages, indices = _messages([_bad()], [_bad()], [query(ADDRESS, OK)])
    decisions = _decisions(messages, indices)
    assert [(d["call"], d["turn"]) for d in decisions] == [(1, 1), (2, 2), (3, 3)]
    assert not decisions[0]["repeated"] and decisions[1]["repeated"]
    for n, stop in enumerate((3, 5, 7), 1):
        assert _decisions(messages[:stop], indices) == decisions[:n]
        issued = {key: i for key, i in indices.items() if i <= n}
        assert _decisions(messages[:stop], issued) == decisions[:n]


@pytest.mark.parametrize("change", ["own_reply", "status", "later_reply", "later_query", "final"])
def test_future_changes_cannot_rewrite_even_a_positive_retry_decision(change):
    messages, indices = _messages([_bad()], [_bad()], [query(ADDRESS, OK)])
    prefix = _decisions(messages[:5], indices)
    assert len(prefix) == 2 and prefix[-1]["repeated"]
    if change == "own_reply":
        messages[5]["content"] = _messages([_bad()], [query(IP)])[0][5]["content"]
    elif change == "status":
        messages[5].update(status="error", error=PRIVATE, return_code=1)
    elif change == "later_reply":
        messages[7]["content"] = PRIVATE
    elif change == "later_query":
        other, _ = _messages([_bad()], [_bad()], [_bad()])
        messages[6:8] = other[6:8]
    else:
        messages[-1]["content"] = PRIVATE
    assert _decisions(messages, indices)[:2] == prefix


@pytest.mark.parametrize(
    "prior",
    [
        "verified",
        "bare",
        "metadata_only",
        "no_metadata",
        "wrong_id",
        "wrong_tool",
        "wrong_outer_tool",
        "wrong_args",
        "transport_error",
        "empty",
        "other_error",
    ],
)
def test_only_a_fully_linked_prior_address_error_can_trigger_a_retry(prior):
    first = {"empty": query(IP), "other_error": query(IP, err=ERRORS["jq"])}.get(prior, _bad())
    messages, indices = _messages([first], [_bad()])
    reply = messages[3]
    header, meta, body = reply["content"].split("\n", 2)
    if prior == "bare":
        reply["content"] = body
    elif prior == "metadata_only":
        reply["content"] = meta + "\n" + body
    elif prior == "no_metadata":
        reply["content"] = header + "\n" + body
    elif prior == "wrong_id":
        reply["content"] = reply["content"].replace(reply["tool_call_id"], messages[5]["tool_call_id"])
    elif prior == "wrong_tool":
        reply["content"] = reply["content"].replace(reply["name"], "kubernetes_tabular_query")
    elif prior == "wrong_outer_tool":
        reply["name"] = "kubernetes_tabular_query"
    elif prior == "wrong_args":
        reply["content"] = reply["content"].replace(IP, ADDRESS)
    elif prior == "transport_error":
        reply.update(error=PRIVATE, return_code=1)
    initial, retry = _decisions(messages[:5], indices)
    assert not initial["repeated"]
    assert bool(retry["repeated"]) == (prior == "verified")


@pytest.mark.parametrize("status", ["success", "error", "no_data", None, False])
def test_explicit_prior_status_must_confirm_success_even_with_a_complete_error_echo(status):
    messages, indices = _messages([_bad()], [_bad()])
    messages[3]["status"] = status
    initial, retry = _decisions(messages[:5], indices)
    assert not initial["repeated"]
    assert bool(retry["repeated"]) == (status == "success")


def test_parallel_dispatches_cannot_observe_each_other_even_after_both_fail():
    messages, indices = _messages([_bad(), _bad()], [_bad()])
    first, second, later = _decisions(messages, indices)
    assert [(d["call"], d["turn"]) for d in (first, second, later)] == [(1, 1), (2, 1), (3, 2)]
    assert not first["repeated"] and not second["repeated"]
    assert later["repeated"]
    for stop in (3, 4, 5):
        assert _decisions(messages[:stop], indices) == [first, second]


def test_delayed_error_becomes_visible_only_after_its_actual_return():
    messages, indices = _messages([_bad()], [query(IP)], [_bad()])
    messages[3], messages[4] = messages[4], messages[3]
    first, second, third = _decisions(messages, indices)
    assert not first["repeated"] and not second["repeated"]
    assert third["repeated"]
    assert _decisions(messages[:4], indices) == [first, second]


def test_only_valid_endpoint_slice_jq_requests_get_decisions_with_their_supplied_call_number():
    messages, indices = _messages(
        [query(IP, kind="pods"), entry("table", change={"kind": "endpointslices"}), _bad()],
        [query(ADDRESS, OK)],
    )
    messages[2]["tool_calls"][2]["function"]["arguments"] = '{"kind":"endpointslices","jq_expr":false}'
    reordered = {cid: 5 - index for cid, index in indices.items()}
    (only,) = _decisions(messages[:-2], reordered)
    assert (only["call"], only["turn"]) == (1, 2)
    assert not only["repeated"]

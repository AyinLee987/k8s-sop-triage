"""Require a real incoming observation before changing an endpoint review group."""

import json
from copy import deepcopy

import pytest
from test_endpoint_port_fields import need, page
from test_endpoint_query import ADDRESS, BAD_IP, IP, ITERATE, OK, query
from test_endpoint_retry import BOTH, FINAL, PARTIAL, PORTS
from test_query_visibility import PRIVATE
from test_tool_followup_ports import _ports, _proposal, _response
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from scripts import endpoint_progress_replay as trial
from triage import endpoint_progress as progress


def _freeze(raw):
    original = deepcopy(raw)
    result = trial._freeze(raw["messages"])
    assert raw == original
    for private in (
        PRIVATE,
        SECRET,
        "TCP",
        "8080",
        ".items",
        "jq_expr",
        "tool_call_id",
        "boutique",
        "Cannot iterate",
    ):
        assert private not in json.dumps(result)
    return result[1]


def test_future_success_does_not_backfill_and_no_update_for_unrelated_page():
    raw = _raw(
        [query(need("{port,protocol}"), err=ITERATE)],
        [page(".port", [8080])],
        [query(ADDRESS, OK)],
        [page("{protocol}", [{"protocol": "TCP"}])],
        [page("{protocol,port}", [{"port": 8080, "protocol": "TCP"}])],
    )
    frozen = _freeze(raw)
    assert [(turn, g["coverage"], g["first_full"]) for turn, (g,) in frozen] == [
        (2, "none", []),
        (3, "partial", []),
        (5, "partial", []),
        (6, "single_page", [5]),
    ]
    assert frozen[0][1][0]["new_errors"] == [1]
    assert frozen[2][1][0]["new_pages"] == [4]
    assert [p["missing"] for p in frozen[2][1][0]["pages"]] == [["protocol"], ["port_number"]]
    raw["tool_calls"].reverse()
    assert _freeze(raw) == frozen
    counts = trial.review(raw)
    assert (counts["touched"], counts["errors"], counts["pages"], counts["references"]) == (4, 1, 3, 3)


def test_late_old_response_and_parallel_new_error_without_archive_order():
    raw = _raw([query(ADDRESS, OK)], [query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])
    raw["messages"].insert(-1, raw["messages"].pop(3))
    raw["tool_calls"].reverse()
    early, late = _freeze(raw)
    assert early[0] == 3 and early[1][0]["coverage"] == "none"
    (group,) = late[1]
    assert group["new_errors"] == [3] and group["new_pages"] == [1]
    assert group["pages"][0]["timing"] == [
        {"error": 2, "relation": "in_flight"},
        {"error": 3, "relation": "together"},
    ]
    assert trial.review(raw)["references"] == 2


def test_one_page_two_goals_with_three_links():
    raw = _raw(
        [query(BOTH, err=BAD_IP)],
        [query(PARTIAL, err=ITERATE)],
        [query(PARTIAL, err=ITERATE)],
        [query(FINAL, PORTS)],
    )
    counts = trial.review(raw)
    assert (counts["updates"], counts["touched"], counts["partial"]) == (5, 4, 2)
    assert counts["pages"] == 1 and counts["references"] == 3 and counts["errors"] == 3
    assert counts["final_decisions"] == 1 and counts["final_partial"] == 2


def test_only_the_exact_binding_can_supply_a_new_protocol_observation():
    original, expr = _proposal(need("{protocol}"))
    raw = _raw([original], [_response(expr, [_ports([{"protocol": "TCP"}])])])
    assert _freeze(raw)[1][1][0]["first_full"] == [2]
    assert trial.review(raw)["single_page"] == 1
    altered = _raw([original], [_response(expr.replace("$slice", "$other"), [_ports([{"protocol": "TCP"}])])])
    assert len(_freeze(altered)) == 1


@pytest.mark.parametrize(
    "damage", ["name", "echo", "bare", "image", "status", "id", "duplicate", "parameters", "selector", "meta"]
)
def test_bad_response_not_used_or_certified(damage):
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    messages = raw["messages"][:-1]
    request = messages[-2]["tool_calls"][0]
    reply = messages[-1]
    if damage == "name":
        reply["name"] = "other"
    if damage == "echo":
        reply["content"] = reply["content"].replace(ADDRESS, IP, 1)
    if damage == "bare":
        reply["content"] = raw["tool_calls"][1]["result"]["data"]
    if damage == "image":
        reply["images"] = [PRIVATE]
    if damage == "status":
        reply["status"] = "error"
    if damage == "id":
        reply["tool_call_id"] = "other"
    if damage == "duplicate":
        messages.append(reply)
    if damage == "parameters":
        request["function"]["params"] = {}
    if damage == "selector":
        request["function"]["arguments"] = request["function"]["arguments"].replace("boutique", "other")
    if damage == "meta":
        reply["content"] = reply["content"].replace(reply["tool_call_id"], "other")
    assert progress.at_decision(messages) == []


def test_failed_receipt_alignment_cannot_change_prefix_decision():
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    before = _freeze(raw)
    raw["tool_calls"][1]["result"]["data"] += " "
    assert _freeze(raw) == before
    with pytest.raises(ValueError):
        trial.review(raw)

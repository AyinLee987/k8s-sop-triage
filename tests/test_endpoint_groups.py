"""A repeated query error and a missing field are different units of work."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, ITERATE, OK, REQUIRED, query
from test_endpoint_retry import BOTH, FINAL, PARTIAL, PORTS
from test_query_visibility import PRIVATE
from test_tool_followup_endpoint import _ALIAS, _DATA, _DUAL, _HOSTS
from test_tool_followup_ports import _ports, _proposal, _response
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from scripts import endpoint_groups_review as trial
from triage import endpoint_groups, tool_followup


def check(raw):
    before = deepcopy(raw)
    result = trial.review(raw)
    assert result["state"] == "ready" and raw == before
    for value in (PRIVATE, SECRET, "jq_expr", ".items", "boutique", "8080", "tool_call_id", "Cannot index"):
        assert value not in json.dumps(result)
    return result["groups"]


def test_shared_projection_across_repeated_errors_but_not_distinct_targets():
    raw = _raw(
        [query(BOTH, err=BAD_IP)],
        [query(PARTIAL, err=ITERATE)],
        [query(REQUIRED, err=ITERATE)],
        [query(FINAL, PORTS)],
    )
    a, b = check(raw)
    assert [e["call"] for e in a["errors"]] == [1, 2]
    assert a["coverage"] == "partial" and a["first_full"] == []
    (page,) = a["pages"]
    assert page["call"] == 4 and page["missing"] == ["addresses"]
    assert b["targets"] == ["ports"] and b["first_full"] == [4]
    summary = trial.summarize([trial.review(raw)])
    assert (summary["distinct_pages"], summary["references"]["later"]) == (1, 3)


def test_page_after_one_error_may_come_before_or_with_the_next():
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK), query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])
    (group,) = check(raw)
    (page,) = group["pages"]
    assert page["ready_label"] and group["first_full"] == [2]
    assert page["timing"] == [
        {"error": 1, "relation": "later"},
        {"error": 3, "relation": "together"},
        {"error": 4, "relation": "prior"},
    ]
    assert [r["status"] for r in tool_followup.audit(raw)["rows"]] == ["exact", "unseen", "unseen"]


def test_prior_issue_delayed_reply_and_archive_reordering():
    raw = _raw([query(_ALIAS, _HOSTS)], [query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    raw["messages"].insert(-1, raw["messages"].pop(3))
    raw["tool_calls"].reverse()
    (group,) = check(raw)
    assert group["first_full"] == [1, 3]
    a, b = group["pages"]
    assert a["turn"] == 1 and a["timing"] == [{"error": 2, "relation": "in_flight"}]
    assert b["turn"] == 3 and b["timing"] == [{"error": 2, "relation": "later"}]


@pytest.mark.parametrize("parallel", [True, False])
def test_never_union_snapshots_even_when_returned_together(parallel):
    addr, port = query(ADDRESS, OK), query(FINAL, PORTS)
    turns = ([addr, port],) if parallel else ([addr], [port])
    (group,) = check(_raw([query(BOTH, err=BAD_IP)], *turns))
    assert group["coverage"] == "partial" and not group["first_full"]
    assert [p["missing"] for p in group["pages"]] == [["ports"], ["addresses"]]


def test_bound_projection_observed_but_not_counted_as_retry():
    failed, edit = _proposal()
    raw = _raw([failed, _response(edit, [_ports([8080])])])
    (group,) = check(raw)
    assert group["first_full"] == [2]
    assert group["pages"][0]["timing"][0]["relation"] == "together"
    assert not tool_followup.audit(raw)["rows"][0]["followups"]


def test_distinct_selection_literals_and_unfiltered_page():
    def where(expr, name):
        return expr.replace("|", f'| select(.metadata.name=="{name}") |', 1)

    raw = _raw(
        [query(where(IP, "one"), err=BAD_IP), query(where(IP, "two"), err=BAD_IP)],
        [query(where(ADDRESS, "two"), OK), query(IP, err=BAD_IP)],
        [query(_DUAL, _DATA)],
    )
    groups = check(raw)
    assert len(groups) == 3
    assert [g["first_full"] for g in groups] == [[], [3], [5]]


@pytest.mark.parametrize(
    "damage", ["echo", "image", "different", "wrong_version", "no_rows", "partial", "bad_type", "selector"]
)
def test_no_upgrade_from_unverified_or_empty_parallel_page(damage):
    good = query(ADDRESS, OK)
    if damage == "wrong_version":
        good = query(ADDRESS, OK, version="v1")
    if damage == "no_rows":
        good = query(ADDRESS)
    if damage == "partial":
        good = query(ADDRESS, OK, notes=["partial"])
    if damage == "bad_type":
        good = query(ADDRESS, [{"ready": [True]}])
    if damage == "selector":
        result = good["result"]
        data = json.loads(result["data"])
        result["params"]["label_selector"] = data["scope"]["label_selector"] = "different"
        result["data"] = json.dumps(data)
    raw = _raw([query(IP, err=BAD_IP), good])
    if damage == "echo":
        target_id = raw["tool_calls"][1]["tool_call_id"]
        reply = next(m for m in raw["messages"] if m.get("tool_call_id") == target_id)
        reply["content"] += " "
    if damage == "image":
        raw["tool_calls"][1]["images"] = [PRIVATE]
    if damage == "different":
        raw["tool_calls"][1]["result"]["data"] += " "
    (group,) = check(raw)
    assert group["coverage"] == "none" and group["pages"] == []


def test_incomplete_record_abstains():
    assert endpoint_groups.inspect({}) == {"state": "abstain", "groups": []}

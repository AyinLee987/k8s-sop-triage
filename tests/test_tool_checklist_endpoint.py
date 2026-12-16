"""Synthetic EndpointSlice checklists retain evidence links without exposing either payload."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, ITERATE, OK, REQUIRED, query
from test_endpoint_retry import BOTH, FINAL, PARTIAL, PORTS
from test_query_visibility import PRIVATE
from test_tool_followup_endpoint import _ALIAS, _DATA, _DUAL, _HOSTS
from test_tool_followup_ports import _ports, _proposal, _response
from test_tool_localization_query import _raw, _table
from test_trajectory_cost import SECRET

from triage import tool_checklist, tool_followup


def _inspect(raw):
    original = deepcopy(raw)
    view = tool_checklist.inspect(raw)
    assert raw == original
    audit = tool_followup.audit(raw)
    assert view["state"] == audit["state"]
    for item, expected in zip(view["rows"], audit["rows"], strict=True):
        assert {k: item[k] for k in expected} == expected
    before = deepcopy(view)
    note = tool_checklist.markdown(view)
    assert view == before
    if view["rows"]:
        assert isinstance(note, str) and any("\u4e00" <= c <= "\u9fff" for c in note)
    text = json.dumps(view, ensure_ascii=False, allow_nan=False) + (note or "")
    for value in (
        PRIVATE,
        SECRET,
        "private-selector",
        "private-report",
        "tool_call_id",
        ".items",
        "jq_expr",
        "$slice",
        "8080",
        "boutique",
        "Cannot index",
        "Cannot iterate",
        "invalid array index",
    ):
        assert value not in text
    return view


def _link(call, turn, visible_from, *sources):
    return {"call": call, "turn": turn, "visible_from": visible_from, "for_calls": list(sources)}


@pytest.mark.parametrize("together", [True, False])
def test_shared_replies_are_indexed_once_but_not_merged_into_a_complete_snapshot(together):
    addresses, ports = query(ADDRESS, OK), query(FINAL, PORTS)
    later = ([addresses, ports],) if together else ([addresses], [ports])
    raw = _raw([query(IP, err=BAD_IP), query(BOTH, err=BAD_IP)], [query(REQUIRED, err=ITERATE)], *later)
    view = _inspect(raw)
    assert view["first"] == view["first_visible"] == [1, 2]
    assert view["first_preview"] == [2]
    assert [(r["call"], r["status"], r["action"], r["edits"]) for r in view["rows"]] == [
        (1, "exact", "verify", ["drop_ip"]),
        (2, "partial", "preview", ["drop_ip", "slice_ports"]),
        (3, "fields", "verify", ["slice_ports", "preserve_missing"]),
    ]
    assert view["reply_links"] == [
        _link(4, 3, 4, 1, 2),
        _link(5, 3, 4, 2, 3) if together else _link(5, 4, 5, 2, 3),
    ]
    note = tool_checklist.markdown(view)
    assert note.count("- #4 ") == note.count("- #5 ") == 1
    assert "对照 #2，有地址，缺端口" in note and "对照 #2，有端口，缺地址" in note
    assert "不同快照" in note and "ready 别名" in note


def test_one_dual_projection_supports_two_failures_without_inventing_a_new_query():
    raw = _raw([query(IP, err=BAD_IP), query(REQUIRED, err=ITERATE)], [query(_DUAL, _DATA)])
    view = _inspect(raw)
    assert view["reply_links"] == [_link(3, 2, 3, 1, 2)]
    assert view["first_preview"] == []
    assert [(r["targets"], r["action"]) for r in view["rows"]] == [
        (["addresses"], "verify"),
        (["ports"], "verify"),
    ]


def test_delayed_first_error_keeps_all_first_visible_and_first_preview_ties():
    raw = _raw(
        [query(IP, err=BAD_IP)],
        [query(REQUIRED, err=ITERATE), query(PARTIAL, err=ITERATE)],
        [query(BOTH, err=BAD_IP)],
        [query(ADDRESS, OK)],
    )
    messages = raw["messages"]
    # The error from turn 1 becomes visible only in turn 4, before the exact probe.
    messages.insert(-3, messages.pop(3))
    raw["tool_calls"].reverse()
    view = _inspect(raw)
    assert view["first"] == [5] and view["first_visible"] == [3, 4]
    assert view["first_preview"] == [3, 4]
    assert view["reply_links"] == [_link(1, 4, 5, 2, 3, 5)]
    by_call = {r["call"]: r for r in view["rows"]}
    assert by_call[5]["action"] == "verify"
    assert by_call[2]["action"] == by_call[3]["action"] == by_call[4]["action"] == "preview"
    assert set(by_call[3]["possible_sources"]) == {"endpoints", "addresses", "nested_ports"}
    assert "不能确定" in tool_checklist.markdown(view)


def test_read_replies_in_visibility_order_then_issue_order_then_archive_number():
    raw = _raw(
        [query(IP, err=BAD_IP)],
        [query(ADDRESS, OK)],
        [query(_ALIAS, _HOSTS), query(_DUAL, _DATA)],
        [query(ADDRESS + " ", OK)],
    )
    messages = raw["messages"]
    messages.insert(-1, messages.pop(5))
    raw["tool_calls"].reverse()
    view = _inspect(raw)
    assert view["reply_links"] == [
        _link(2, 3, 4, 5),
        _link(3, 3, 4, 5),
        _link(4, 2, 5, 5),
        _link(1, 4, 5, 5),
    ]
    [hit] = view["rows"]
    assert hit["action"] == "verify" and hit["status"] == "exact"
    assert view["first_preview"] == []


def test_exact_parameters_are_insufficient_when_a_target_field_is_missing():
    original = _DUAL.replace(".addresses[]?", ".addresses[]?.ip")
    later = query(_DUAL, [{"hosts": [PRIVATE], "sockets": []}])
    view = _inspect(_raw([query(original, err=BAD_IP)], [later]))
    [hit] = view["rows"]
    [reply] = hit["followups"]
    assert reply["exact"] is True and reply["fields"] == ["addresses"]
    assert hit["status"] == "partial" and hit["action"] == "preview"
    assert hit["edits"] == ["drop_ip"] and view["first_preview"] == [1]


def test_verified_bound_port_repair_is_a_check_even_if_a_draft_exists():
    failed, edited = _proposal()
    raw = _raw([failed], [_response(edited, [_ports([8080])])])
    view = _inspect(raw)
    [hit] = view["rows"]
    assert hit["status"] == "exact" and hit["action"] == "verify"
    assert hit["edits"] == ["slice_ports", "preserve_missing"]
    assert view["first_preview"] == [] and view["reply_links"] == [_link(2, 2, 3, 1)]
    note = tool_checklist.markdown(view)
    assert "核实目标" in note and "不能证明" in note and "预览修正" not in note


def test_no_executable_draft_for_an_unsupported_diagnostic_or_an_overlong_rewrite():
    long = REQUIRED.rjust(4096)
    selective = IP.replace("|", '| select(.metadata.name=="private-selector") |')
    raw = _raw([_table(), query(long, err=ITERATE)], [query(selective, err=BAD_IP)])
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(
        {"root_causes": [], "explanation": "private-report"}
    )
    view = _inspect(raw)
    assert view["first"] == [1, 2] and view["first_preview"] == [3]
    assert [(r["status"], r["action"], r["edits"]) for r in view["rows"]] == [
        ("unsupported", "manual", []),
        ("unseen", "manual", []),
        ("unseen", "preview", ["drop_ip"]),
    ]
    assert view["reply_links"] == []


@pytest.mark.parametrize("damage", ["same_turn", "missing_echo", "different_scope", "different_body"])
def test_unverified_or_concurrent_reply_never_suppresses_a_preview(damage):
    failed, good = query(IP, err=BAD_IP), query(ADDRESS, OK)
    if damage == "different_scope":
        result = good["result"]
        payload = json.loads(result["data"])
        payload["scope"]["label_selector"] = result["params"]["label_selector"] = "app=private-selector"
        result["data"] = json.dumps(payload)
    raw = _raw([failed, good]) if damage == "same_turn" else _raw([failed], [good])
    if damage == "missing_echo":
        reply = raw["messages"][5]
        reply["content"] = reply["content"].split("\n", 1)[1]
    elif damage == "different_body":
        raw["tool_calls"][1]["result"]["data"] += " "
    view = _inspect(raw)
    [hit] = view["rows"]
    assert hit["status"] == "unseen" and hit["action"] == "preview"
    assert view["first_preview"] == [1] and view["reply_links"] == []


@pytest.mark.parametrize("damage", ["missing_reply", "late_reply", "compressed", "turn_count", "report"])
def test_incomplete_or_unreviewable_history_has_no_checklist_actions(damage):
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    if damage == "missing_reply":
        raw["messages"].pop(5)
    elif damage == "late_reply":
        raw["messages"].append(raw["messages"].pop(5))
    elif damage == "compressed":
        raw["num_compactions"] = 1
    elif damage == "turn_count":
        raw["num_llm_calls"] += 1
    else:
        raw["result"] = raw["messages"][-1]["content"] = '{"root_causes":['
    view = _inspect(raw)
    assert view["state"] == "abstain"
    assert all(view[key] == [] for key in ("rows", "first", "first_visible", "first_preview", "reply_links"))


def test_clean_history_has_no_fake_verification_task():
    view = _inspect(_raw([query(ADDRESS, OK)]))
    assert view["state"] == "ready"
    assert all(view[key] == [] for key in ("rows", "first", "first_visible", "first_preview", "reply_links"))


def test_first_preview_tracks_issue_order_even_when_another_failure_arrives_earlier():
    raw = _raw([query(IP, err=BAD_IP)], [query(REQUIRED, err=ITERATE)], [_table()])
    messages = raw["messages"]
    messages.insert(-1, messages.pop(3))
    view = _inspect(raw)
    assert view["first"] == view["first_preview"] == [1]
    assert view["first_visible"] == [2]
    assert [r["visible_from"] for r in view["rows"]] == [4, 3, 4]


def test_evidence_for_another_filter_must_not_hide_the_unmatched_failure():
    selective = IP.replace("|", '| select(.metadata.name=="private-selector") |')
    raw = _raw([query(IP, err=BAD_IP), query(selective, err=BAD_IP)], [query(ADDRESS, OK)])
    view = _inspect(raw)
    assert view["first"] == [1, 2] and view["first_preview"] == [2]
    assert view["reply_links"] == [_link(3, 2, 3, 1)]
    assert [(r["status"], r["action"]) for r in view["rows"]] == [
        ("exact", "verify"),
        ("unseen", "preview"),
    ]

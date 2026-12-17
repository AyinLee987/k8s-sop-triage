"""A different projection can already show the fields a proposed repair would read."""

import json
from copy import deepcopy

import pytest
from test_endpoint_port_fields import need, page
from test_endpoint_query import ADDRESS, BAD_IP, IP, ITERATE, OK, query
from test_review_queue_context import _local
from test_tool_coach_query import _prefix
from test_tool_followup_ports import _ports, _proposal, _response
from test_tool_localization_query import _raw

from triage import tool_retry_context as ctx


def _bad():
    return query(need("{port,protocol}"), err=ITERATE)


def _full():
    return page("{port,protocol}", [{"port": 8080, "protocol": "TCP"}])


def _plan(messages):
    prior = deepcopy(messages)
    (row,) = ctx.plan(messages)["issues"]
    assert prior == messages
    view = ctx.at_decision(messages)
    (local,) = view.values()
    assert local["route"] == row["route"]
    rendered = json.dumps(row) + json.dumps(list(view.items())) + ctx.describe(row) + ctx.describe(local)
    for secret in ("8080", "TCP", "boutique", "private", "tool_call_id", "jq_expr", ".items", "Cannot iterate"):
        assert secret not in rendered
    for item in row.get("field_pages", []):
        assert set(item) == {"missing", "fields", "ready_label"}
    return local


@pytest.mark.parametrize("together", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("full", [False, True])
def test_queue_distinguishes_existing_fields_from_identical_requests(together, reverse, full):
    reply = _full() if full else page(".port", [8080])
    raw = _raw([_bad(), reply]) if together else _raw([reply], [_bad()])
    if reverse:
        raw["tool_calls"].reverse()
    ctx_preview = _plan(raw["messages"][:-1])
    (hint,), note = _local(raw)
    assert hint["action"] == "preview" and hint["next"] == ctx_preview
    assert hint["issued"] == (1 if together else 2)
    assert hint["call"] == (3 - hint["issued"] if reverse else hint["issued"])
    assert not ctx_preview["links"] and not ctx_preview["prior"]
    assert ctx_preview["route"] == ("inspect_fields" if full else "check_missing")
    (item,) = ctx_preview["field_pages"]
    assert item["issued"] == 3 - hint["issued"] and item["visible_from"] == 2
    assert ("本页字段齐全" in note) == full
    assert ("这页还缺传输协议" in note) == (not full)


@pytest.mark.parametrize("reverse", [False, True])
def test_split_pages_never_resolve_fields_and_future_success_cannot_change_the_next_step(reverse):
    earlier = [page(".port", [8080]), page("{protocol}", [{"protocol": "TCP"}])]
    if reverse:
        earlier.reverse()
    raw = _raw(earlier, [_bad()], [_full()])
    (hint,), note = _local(raw)
    assert hint["next"]["route"] == "check_missing"
    assert {tuple(p["missing"]) for p in hint["next"]["field_pages"]} == {("protocol",), ("port_number",)}
    assert "不能跨页拼接" in note
    assert _plan(_prefix(earlier, [_bad()])) == hint["next"]
    assert ctx.at_decision(raw["messages"][:-1]) == {}


@pytest.mark.parametrize("pending", [False, True])
def test_an_identical_candidate_keeps_priority_and_is_not_an_alternate_source(pending):
    issue, edit = _proposal(need("{port,protocol}"))
    exact = _response(edit, [_ports([{"port": 8080, "protocol": "TCP"}])])
    messages = _prefix([_full(), exact], [issue])
    if pending:
        cid = messages[2]["tool_calls"][1]["id"]
        messages = [m for m in messages if m.get("tool_call_id") != cid]
    row = _plan(messages)
    assert row["route"] == ("wait" if pending else "inspect_reply")
    assert [p["issued"] for p in row["field_pages"]] == [1]
    assert [l["issued"] for l in row["links"]] == [2]


def test_ready_label_warning_follows_alias_and_near_request_not_used():
    bad = query(IP.replace("ready", "hosts"), err=BAD_IP)
    row = _plan(_prefix([query(ADDRESS, OK)], [bad]))
    assert row["route"] == "inspect_fields" and "ready 别名" in ctx.describe(row)
    near = _plan(_prefix([query(ADDRESS.replace(" | ", "|"), OK)], [query(IP, err=BAD_IP)]))
    assert near["route"] == "compare_requests" and "field_pages" not in near


@pytest.mark.parametrize(
    "state", ["different", "other_field", "echo", "params", "type", "bare", "newer", "conflict"]
)
def test_scope_and_evidence_guards(state):
    old = _full()
    if state == "different":
        old = query(
            '.items[]|select(.metadata.name=="red")|{p:[.ports[]?|{protocol,port}]}',
            [{"p": [{"port": 8080, "protocol": "TCP"}]}],
        )
    if state == "other_field":
        old = page("{protocol:.appProtocol}", [{"protocol": "TCP"}])
    if state == "conflict":
        old = query(
            ".items[]|{p:.ports,x:[.endpoints[].conditions.ready],y:[.endpoints[]?.conditions.ready]}",
            [{"p": [{"protocol": "TCP", "port": 8080}], "x": [True], "y": [False]}],
        )
    messages = _prefix([old], [_bad()])
    if state == "echo":
        messages[3]["content"] = messages[3]["content"].replace(".items", ".other", 1)
    if state == "params":
        messages[2]["tool_calls"][0]["function"]["params"] = {}
    if state == "type":
        messages[3]["images"] = ["private"]
    if state == "bare":
        messages[3]["content"] = old["result"]["data"]
    if state == "newer":
        messages = _prefix([_bad()])
    assert "field_pages" not in _plan(messages)


def test_two_separate_goals_consult_the_same_page_independently():
    messages = _prefix([page(".port", [8080])], [query(need("{port}"), err=ITERATE), _bad()])
    decisions = ctx.at_decision(messages)
    assert [d["route"] for d in decisions.values()] == ["inspect_fields", "check_missing"]
    assert all(d["field_pages"][0]["issued"] == 1 for d in decisions.values())
    assert ctx.overview(decisions.values()) == "核对其他回包 1 项、核对缺少字段 1 项"


def test_shared_preview_comparison_still_has_priority():
    messages = _prefix([_full()], [_bad(), _bad()])
    rows = ctx.plan(messages)["issues"]
    assert len(rows) == 2 and all(r["route"] == "compare_previews" and r["field_pages"] for r in rows)

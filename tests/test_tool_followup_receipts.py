"""Isolate conflicting receipts without hiding a different, fully bound follow-up."""

from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_table_columns import _REPAIRED, _service, _table
from test_tool_followup_log import example
from test_tool_localization_query import _raw

from triage import holmes_io, tool_checklist

_TOOLS = ("table", "endpoint", "logs")
_CONFLICTS = (
    "result.tool_call_id",
    "result.tool_name",
    "result.name",
    "result.role",
    "client.params",
    "client.name",
    "client.role",
    "client.data",
    "request.params",
    "request.data",
    "request.tool_call_id",
    "request.tool_name",
    "function.tool_call_id",
    "function.params",
    "function.data",
    "function.images",
    "reply.data",
    "reply.params",
    "reply.tool_name",
    "reply.function",
    "result.function_call",
    "client.arguments",
    "reply.custom",
)


def _case(tool, copies=1):
    if tool == "table":
        return _raw([_service()], *[[_table("services", _REPAIRED, count=1)] for _ in range(copies)])
    if tool == "endpoint":
        return _raw([query(IP, err=BAD_IP)], *[[query(ADDRESS, OK)] for _ in range(copies)])
    assert tool == "logs"
    return example(*({} for _ in range(copies))) | {"prompt_version": "v4"}


def _parts(raw, number):
    requests, replies = holmes_io.completed_tools(raw["messages"])
    client = raw["tool_calls"][number - 1]
    cid = client["tool_call_id"]
    request = requests[cid]
    return {
        "client": client,
        "result": client["result"],
        "request": request,
        "function": request["function"],
        "reply": replies[cid],
    }


def _damage(raw, number, conflict):
    position, field = conflict.split(".")
    data = {
        "images": ["private-conflict"],
        "params": {"label": "private-conflict"},
        "function": {"name": "private-conflict"},
        "function_call": {"name": "private-conflict"},
        "custom": {"type": "private-conflict"},
    }
    _parts(raw, number)[position][field] = data.get(field, "private-conflict")


def _links(view):
    return [
        link["call"]
        for row in view["rows"]
        for link in row.get("column_review", {}).get("later", row["followups"])
    ]


@pytest.mark.parametrize("tool", _TOOLS)
@pytest.mark.parametrize("number", (1, 2))
@pytest.mark.parametrize("conflict", _CONFLICTS)
def test_conflict_cannot_support_a_link_at_either_end(tool, number, conflict):
    raw = _case(tool)
    _damage(raw, number, conflict)
    before = deepcopy(raw)
    view = tool_checklist.inspect(raw)
    assert view["state"] == "ready" and not view["reply_links"]
    assert not _links(view) and "private-conflict" not in str(view)
    if number == 1:
        assert not view["rows"]
    else:
        (row,) = view["rows"]
        assert row["call"] == 1 and row["action"] == "preview"
    assert before == raw


@pytest.mark.parametrize("tool", _TOOLS)
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("conflict", _CONFLICTS)
def test_bad_call_never_supplies_or_hides_an_independent_followup(tool, reverse, conflict):
    raw = _case(tool, 2)
    _damage(raw, 2, conflict)
    if reverse:
        raw["tool_calls"].reverse()
    view = tool_checklist.inspect(raw)
    assert view["state"] == "ready"
    (row,) = view["rows"]
    assert row["call"] == (3 if reverse else 1)
    assert _links(view) == [1 if reverse else 3]
    assert row["action"] == "verify"


@pytest.mark.parametrize("tool", _TOOLS)
@pytest.mark.parametrize("duplicate", [False, True])
def test_consistent_explicit_metadata_matches_omitted_optional_fields(tool, duplicate):
    raw = _case(tool)
    clean = tool_checklist.inspect(raw)
    assert _links(clean) == [2]
    for n in (1, 2):
        parts = _parts(raw, n)
        name = parts["client"]["tool_name"]
        cid = parts["client"]["tool_call_id"]
        for key, part in parts.items():
            if duplicate:
                part.update(tool_name=name, tool_call_id=cid, name=name)
                if key not in {"request", "function"}:
                    part["role"] = "tool"
            part.update(images=[])
            if key != "result":
                part["data"] = ""
    assert tool_checklist.inspect(raw) == clean

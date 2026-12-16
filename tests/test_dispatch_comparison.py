"""Compare pending decisions with later diagnostics using synthetic Holmes messages only."""

import json
from copy import deepcopy

import pytest
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import query
from test_log_filter_guard import CONFLICT
from test_log_stages import page
from test_query_arguments import _FILTER, _LABEL
from test_query_arguments_history import _history
from test_query_visibility import PRIVATE
from test_table_columns import _service
from test_table_dispatch import _reduced
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from scripts import dispatch_comparison


def _empty_page():
    args, body = page(total=7, matched=4, excluded=4, **CONFLICT)
    return result(body=body, params=args, status="no_data", size=13)


def _mixed(*, successful=False):
    raw = _raw(
        [_bad(), result(name="private-other", size=7), _service()],
        [
            _empty_page(),
            query(SECOND) if successful else _bad(SECOND),
            _reduced(),
        ],
    )
    raw["tool_calls"].reverse()
    return raw


def _audit(raw):
    original = deepcopy(raw)
    report = dispatch_comparison.audit(raw)
    assert raw == original
    assert report["requests"] == len(raw["tool_calls"])
    assert report["total_tokens"] == raw["total_tokens"]
    assert all(type(row["preview"]) is bool for row in report["rows"])
    public = json.dumps(report, ensure_ascii=False, allow_nan=False)
    for marker in (
        SECRET,
        PRIVATE,
        "private-",
        _FILTER,
        _LABEL,
        CONFLICT["pod_name"],
        ".items",
        ".metadata",
        "SYNTH_1",
        "PORT_27",
        "tool_call_id",
        "tool_call_metadata",
        "Cannot index",
        "invalid array index",
    ):
        assert marker not in public
    return report["rows"]


def test_one_row_per_affected_request_with_independent_archive_positions_and_token_costs():
    raw = _mixed()
    rows = _audit(raw)
    # Issued #2 is quiet. #5 has both an early preview and a verified error in a nominally successful reply.
    fields = ("issued", "call", "turn", "position", "before", "preview", "after", "visible_from")
    assert [tuple(row[k] for k in fields) for row in rows] == [
        (1, 6, 1, 1, None, False, "jq_index", 2),
        (3, 4, 1, 3, None, False, "columns", 2),
        (4, 3, 2, 1, "log_filter", False, None, None),
        (5, 2, 2, 2, "endpoint", True, "jq_index", 3),
        (6, 1, 2, 3, "table_columns", True, None, None),
    ]
    assert [(r["status"], r["tokens_once"], r["exposure"]) for r in rows] == [
        ("success", 11, 22),
        ("success", 11, 22),
        ("no_data", 13, 13),
        ("success", 11, 11),
        ("success", 11, 11),
    ]
    # The fixture originally returned responses in reverse order within each batch.
    messages = raw["messages"]
    for pos in (3, 7):
        messages[pos : pos + 3] = reversed(messages[pos : pos + 3])
    assert _audit(raw) == rows
    raw["tool_calls"].reverse()
    assert _audit(raw) == [{**row, "call": row["issued"]} for row in rows]


def test_changing_a_later_diagnostic_preserves_the_earlier_decision():
    previous = _audit(_mixed())
    updated = _audit(_mixed(successful=True))
    assert updated == [{**r, "after": None, "visible_from": None} if r["issued"] == 5 else r for r in previous]


@pytest.mark.parametrize("other,preview", [("jq", True), ("table", False)])
def test_identical_repair_candidates_remain_distinct_requests(other, preview):
    raw = _history(["table", other])
    raw["tool_calls"].reverse()
    rows = _audit(raw)
    assert [(r["issued"], r["call"]) for r in rows] == [(1, 2), (2, 1)]
    for row in rows:
        assert row["before"] == "arguments" and row["preview"] is preview
        assert row["after"] == "query_unquoted" and row["visible_from"] == 2
        assert row["status"] == "success"


def test_a_quiet_record_contributes_all_requests_and_no_notices():
    assert _audit(_raw([query(".items")])) == []


@pytest.mark.parametrize("issue", ["request", "reply", "archive", "tool", "compaction"])
def test_invalid_alignment_invalidates_the_entire_comparison(issue):
    raw = _mixed()
    calls, messages = raw["tool_calls"], raw["messages"]
    if issue == "request":
        a, b, _ = messages[6]["tool_calls"]
        a["id"] = b["id"]
    elif issue == "reply":
        messages[8]["tool_call_id"] = messages[7]["tool_call_id"]
    elif issue == "archive":
        calls[2]["tool_call_id"] = calls[1]["tool_call_id"]
    elif issue == "tool":
        calls[2]["tool_name"] = "kubernetes_jq_query"
    else:
        raw["num_compactions"] = 1
    with pytest.raises(ValueError):
        dispatch_comparison.audit(raw)


@pytest.mark.parametrize(
    "part,key",
    [
        ("call", "name"),
        ("call", "tool_call_id"),
        ("call", "params"),
        ("result", "tool_call_id"),
        ("result", "tool_name"),
        ("result", "name"),
        ("result", "params"),
        ("result", "data"),
    ],
)
def test_an_early_only_filter_warning_still_needs_its_own_receipt(part, key):
    raw = _raw([_empty_page()])
    (row,) = _audit(raw)
    assert row["before"] == "log_filter" and row["after"] is None
    (call,) = raw["tool_calls"]
    target = call if part == "call" else call["result"]
    if key == "params":
        target[key] = {**call["result"]["params"], "filter": "private-other"}
    else:
        target[key] = "private-conflict"
    with pytest.raises((KeyError, ValueError)):
        dispatch_comparison.audit(raw)

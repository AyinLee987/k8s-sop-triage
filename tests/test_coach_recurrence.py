"""Synthetic coach histories. A new mistake may be related without repeating a request."""

import json
from copy import deepcopy

import pytest
from test_coach_experiment_v2 import V2, tagged_v2
from test_coach_feedback import _tag
from test_coach_followup import tag_history
from test_log_arguments import ERR, FIXED, LOG, META, SECRET, broken
from test_query_arguments import _FILTER, _LABEL
from test_query_arguments import broken as broken_query
from test_query_arguments_history import _control, _history, _messages
from test_tool_localization_query import _raw, _table
from test_trajectory_review import log_trace

from triage import coach_experiment, coach_feedback, grading_feedback


def _bad(limit=10, *, pod=FIXED["pod_name"], field="filter", missing=False):
    params = {**FIXED, "pod_name": pod, "limit": limit, "exclude_filter": "private-omission"}
    return broken(params, field, replacement="" if missing else None)


def _logs(*turns):
    """Each argument is one assistant turn. None represents an ordinary successful read."""
    groups = [
        [("success", FIXED, LOG) if args is None else ("error", args, "") for args in turn] for turn in turns
    ]
    raw = log_trace(*groups)
    for call in raw["tool_calls"]:
        result = call["result"]
        if result["status"] == "error":
            result.update(params={}, error=ERR)
        else:
            result.update(params=deepcopy(FIXED), data=LOG)
    for msg in raw["messages"]:
        if msg["role"] == "tool" and not msg["content"]:
            header = META.replace('"0"', json.dumps(msg["tool_call_id"]))
            msg["content"] = header + ERR + ":\n\n"
    return tag_history(raw)


def _rows(raw, mode=coach_feedback.MODE):
    before = deepcopy(raw)
    fields = grading_feedback.verified_assignment(raw)
    assert fields[coach_experiment.MODE] == mode
    from triage.coach_recurrence import inspect

    view = inspect(raw, mode=mode)
    assert raw == before
    public = json.dumps(view["rows"], ensure_ascii=False, allow_nan=False)
    for value in (
        SECRET,
        _FILTER,
        _LABEL,
        "shippingservice-x",
        "shippingservice-y",
        "frontend-synthetic",
        "private-omission",
        "2025-01-01",
        "tool_call_id",
        "tool_call_metadata",
        "root_causes",
        "Invalid JSON",
        ".metadata.name",
        "LOG QUERY METADATA",
    ):
        assert value not in public
    by_call = {r["call"]: r for r in view["rows"]}
    assert len(by_call) == len(view["rows"]) == fields[coach_experiment.COUNT]
    for row in by_call.values():
        assert type(row["exact"]) is bool
        assert type(row["depth"]) is int
        if row["source"] is None:
            assert row["depth"] == 1 and row["target"] is None and not row["exact"]
        else:
            source = by_call[row["source"]]
            assert source["visible_from"] <= row["turn"] < row["visible_from"]
            assert row["depth"] == source["depth"] + 1
            assert row["target"] in ("same", "changed", "unknown")
    return by_call


def _links(rows):
    return {n: (row["source"], row["depth"], row["target"], row["exact"]) for n, row in rows.items()}


ROOT = (None, 1, None, False)


def test_changed_limits_are_recurrent_even_when_the_original_request_never_repeats():
    rows = _rows(_logs([_bad(10)], [_bad(20)], [_bad(30)]))
    assert {row["code"] for row in rows.values()} == {"log_unquoted"}
    assert _links(rows) == {1: ROOT, 2: (1, 2, "same", False), 3: (2, 3, "same", False)}


def test_malformed_logs_compare_exact_wire_text_even_when_every_client_received_empty_parameters():
    rows = _rows(_logs([_bad()], [_bad()], [" " + _bad()], [" " + _bad()]))
    assert _links(rows) == {1: ROOT, 2: (1, 2, "same", True), 3: (2, 3, "same", False), 4: (3, 4, "same", True)}


@pytest.mark.parametrize("other", ["shippingservice-y", "frontend-synthetic"])
def test_changing_pod_keeps_the_error_family_but_marks_a_different_target(other):
    rows = _rows(_logs([_bad()], [_bad(pod=other)], [_bad(15, pod=other)], [_bad()]))
    assert _links(rows) == {
        1: ROOT,
        2: (1, 2, "changed", False),
        3: (2, 3, "same", False),
        4: (3, 4, "changed", False),
    }


def test_other_fields_and_codes_have_their_own_roots_and_do_not_displace_a_matching_predecessor():
    rows = _rows(_logs([_bad()], [_bad(field="exclude_filter")], [_bad(missing=True)], [_bad(30)]))
    assert rows[1]["code"] == rows[2]["code"] == "log_unquoted"
    assert rows[3]["code"] == "log_missing_value"
    assert _links(rows) == {1: ROOT, 2: ROOT, 3: ROOT, 4: (1, 2, "same", False)}


def test_successful_reads_do_not_create_hints_or_break_predecessor_links():
    assert _rows(_logs([None])) == {}
    assert _links(_rows(_logs([_bad()], [None], [_bad()]))) == {1: ROOT, 3: (1, 2, "same", True)}


def test_parallel_hints_cannot_follow_each_other_and_equal_arrival_prefers_the_larger_call_number():
    raw = _logs([_bad(), _bad(20)], [_bad(20), _bad()], [_bad(20)])
    # Interleaving is an implementation detail. log_trace returns replies in reverse order.
    rows = _rows(raw)
    assert _links(rows) == {
        1: ROOT,
        2: ROOT,
        3: (2, 2, "same", True),
        4: (2, 2, "same", False),
        5: (4, 3, "same", False),
    }


@pytest.mark.parametrize("same_field", [True, False])
def test_delayed_visibility_takes_priority_over_request_order_then_latest_turn_wins(same_field):
    third = _bad(30) if same_field else _bad(30, field="exclude_filter")
    raw = _logs([_bad()], [_bad(20)], [third], [_bad()])
    history = raw.pop("messages")
    history.insert(-3, history.pop(1))  # R1 arrives after R3, before the fourth request.
    raw["conversation_history"] = history
    raw["tool_calls"].reverse()
    rows = _rows(raw)
    assert {(n, row["turn"], row["visible_from"]) for n, row in rows.items()} == {
        (4, 1, 4),
        (3, 2, 3),
        (2, 3, 4),
        (1, 4, 5),
    }
    assert _links(rows) == {
        4: ROOT,
        3: ROOT,
        2: (3, 2, "same", False) if same_field else ROOT,
        1: (2, 3, "same", False) if same_field else (4, 2, "same", True),
    }


def test_v2_query_argument_hints_are_separate_from_an_unrelated_success_and_other_tool():
    raw = tagged_v2(["table"], [_control("jq", rows=1)], ["jq"], ["table"], ["jq"])
    rows = _rows(raw, mode=V2)
    assert {row["code"] for row in rows.values()} == {"query_unquoted"}
    assert {n: (r["source"], r["depth"], r["exact"]) for n, r in rows.items()} == {
        1: (None, 1, False),
        3: (None, 1, False),
        4: (1, 2, True),
        5: (3, 2, True),
    }


def test_v2_same_label_selector_error_in_two_tools_requires_two_independent_chains():
    raw = _history(["table"], ["jq"], ["table"], ["jq"])
    raw[coach_experiment.MODE] = V2
    for i, kind in enumerate(["table", "jq", "table", "jq"]):
        request, reply = _messages(raw, i)
        request["function"]["arguments"] = broken_query(kind, field="label_selector")
        note = coach_feedback.hint(request, reply, mode=V2)
        assert note and "label_selector" in note
        reply.update(_tag(reply, note))
    rows = _rows(raw, mode=V2)
    assert {n: row["source"] for n, row in rows.items()} == {1: None, 2: None, 3: 1, 4: 2}


def test_valid_arguments_ignore_key_order_and_whitespace_when_matching_an_exact_repeat():
    raw = _raw([_table()], [_table()])
    fn = _messages(raw, 1)[0]["function"]
    fn["arguments"] = json.dumps(dict(reversed(list(json.loads(fn["arguments"]).items()))), indent=2)
    rows = _rows(tag_history(raw))
    assert rows[1]["code"] == rows[2]["code"] == "columns"
    assert rows[2]["source"] == 1 and rows[2]["exact"]

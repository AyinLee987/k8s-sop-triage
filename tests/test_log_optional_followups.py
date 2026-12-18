"""Synthetic comparisons with independently timed, reordered and missing receipts."""

import json
from copy import deepcopy

import log_optional_followups as follow
import pytest
from test_log_arguments import ERR, broken
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from triage import tool_evidence

_ERROR = "Error fetching logs: Unknown string format: null"
_START = "2025-01-01T00:00:00Z"
_END = "2025-01-01T00:01:00Z"
_FIXED = {
    "namespace": "boutique",
    "pod_name": "frontend-synthetic",
    "start_time": _START,
    "end_time": _END,
    "filter": None,
    "exclude_filter": None,
    "limit": 20,
}
_OPEN = {**_FIXED, "start_time": "-60", "end_time": None}
_BROKEN = {**_OPEN, "end_time": "null"}


def _page(*, now=_END, multi=False, empty=False, **changes):
    params = {**_FIXED, **changes}
    bar = "=" * 80
    body = [
        bar,
        "LOG QUERY METADATA",
        bar,
        "Time Context:",
        f"- Query executed at: {now} (UTC)",
        "Query Parameters:",
        f"- Pod: {params['pod_name']}",
        f"- Namespace: {params['namespace']}",
        "- Log source: Current and previous container logs",
        f"- Log time range: {params['start_time']} (UTC) to {params['end_time'] or 'now'} (UTC)",
    ]
    if multi:
        body += ["- Container(s): Multiple containers"]
    body += [f"Total logs found before filtering: {int(not empty)}"]
    if params["filter"]:
        body += [
            "Filtering Applied:",
            f"  1. Include filter: '{params['filter']}'",
            "     → Matched: 1 logs (100.0% of total)",
        ]
    if empty:
        body += ["Display: Showing all 0 logs", "Result: No logs found for this pod"]
    else:
        body.insert(0, (params["filter"] or "") + SECRET)
        body += ["Display: Showing all 1 logs"]
    return result(
        params=params,
        body="\n".join([*body, bar]),
        status="no_data" if empty else "success",
    )


def _history(*turns, sibling=False, quote=False):
    error = ERR if quote else _ERROR
    failure = result(
        params={} if quote else _BROKEN, status="error", body=error + ":\n\n"
    )
    first = [failure, _page()] if sibling else [failure]
    record = _raw(first, *turns)
    client = record["tool_calls"][0]
    client["result"].update(error=error, data="")
    if quote:
        req = record["messages"][2]["tool_calls"][0]
        req["function"]["arguments"] = broken({**_OPEN, "filter": "timeout"})
        header = {k: client[k] for k in ("tool_name", "tool_call_id")}
        record["messages"][3]["content"] = (
            tool_evidence._META + json.dumps(header) + error + ":\n\n"
        )
    return record


def _one(raw):
    before = deepcopy(raw)
    (row,) = follow._trace(raw["messages"], raw["tool_calls"])
    assert raw == before
    text = json.dumps(row)
    assert not any(
        v in text
        for v in (SECRET, _START, _END, "frontend", "boutique", "timeout", _ERROR)
    )
    return row


def test_equal_arguments_are_distinct_from_equal_duration_or_a_fixed_interval():
    record = _history(
        [_page(**_OPEN)],
        [_page(limit=12), _page()],
        [_page(start_time="2025-01-01T00:00:05Z")],
    )
    record["tool_calls"].reverse()
    row = _one(record)
    assert row["choice"] == "open_end" and row["later_logs"] == 4
    assert [p["issued"] for p in row["pairs"]] == [2, 3, 4, 5]
    moving, smaller, matching, shorter = [p["checks"] for p in row["pairs"]]
    assert (
        "same_parameters" in moving
        and "same_time_arguments" in moving
        and "absolute" not in moving
    )
    assert "same_duration_filters" in smaller and "same_limit" not in smaller
    assert (
        "same_duration_filters_limit" in matching
        and "same_time_arguments" not in matching
    )
    assert "same_filters_limit" in shorter and "same_duration" not in shorter
    counts = follow._summary([row])
    assert counts["qualified"] == {
        "requests": 1,
        "pairs": 3,
        "statuses": {"success": 3},
    }
    assert counts["same_duration_filters_limit"]["pairs"] == 1


def test_quote_preview_compares_the_repaired_filter_and_never_refills_from_later():
    row = _one(
        _history([_page(filter="timeout"), _page(filter="different")], quote=True)
    )
    assert row["choice"] == "lookback_filter"
    assert "same_duration_filters_limit" in row["pairs"][0]["checks"]
    assert "same_filters" not in row["pairs"][1]["checks"]


def test_identical_failed_request_is_counted_without_claiming_a_verified_log_page():
    text = "Tool call failed: synthetic execution failure"
    raw = _history([result(params=_OPEN, status="error", body=text + ":\n\n")])
    raw["tool_calls"][1]["result"].update(error=text, data="")
    row = _one(raw)
    (pair,) = row["pairs"]
    assert pair["status"] == "other_error"
    assert pair["checks"] == ["same_target", "identical_request", "same_source"]
    counts = follow._summary([row])
    assert counts["identical_request"]["pairs"] == 1
    assert not counts["same_parameters"]["pairs"]


def test_unrecognized_sources_cannot_match_each_other(monkeypatch):
    monkeypatch.setattr(follow.trajectory, "_log_source", lambda _: None)
    with pytest.raises(ValueError):
        _one(_history([_page()]))


def test_sibling_wrong_namespace_changed_source_and_terminal_reply():
    record = _history(
        [_page(namespace="another"), _page(pod_name="frontend-other")],
        [_page(container="server")],
        [_page()],
        sibling=True,
    )
    record["messages"].pop()  # No decision sees the last tool reply.
    row = _one(record)
    assert row["later_logs"] == 3
    (changed,) = row["pairs"]
    assert changed["issued"] == 5 and changed["checks"] == ["same_target"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"now": _START}, "unclosed"),
        ({"multi": True}, "multiple_containers"),
        ({"filter": "null"}, "ambiguous_filter"),
        ({"filter": ".*"}, "ambiguous_filter"),
    ],
)
def test_absolute_arguments_alone_do_not_prove_eligibility(change, reason):
    (pair,) = _one(_history([_page(**change)]))["pairs"]
    assert "absolute" in pair["checks"] and reason in pair["checks"]
    assert "qualified" not in pair["checks"]


def test_clock_or_source_mismatch_and_empty_page_stay_distinct():
    inconsistent = _page()
    data = inconsistent["result"]["data"].replace(
        "- Pod: frontend-synthetic", "- Pod: other"
    )
    inconsistent["result"]["data"] = data
    row = _one(_history([inconsistent], [_page(empty=True)]))
    first, second = row["pairs"]
    assert "unchecked_page" in first["checks"]
    assert "qualified" in second["checks"] and second["status"] == "no_data"
    assert "unfiltered_nonempty_display" not in second["checks"]


@pytest.mark.parametrize("damage", ["error", "success", "missing", "identity"])
def test_unbound_receipt_aborts_instead_of_reclassifying(damage):
    raw = _history([_page()])
    if damage == "error":
        raw["tool_calls"][0]["result"]["error"] = "different"
    elif damage == "success":
        raw["tool_calls"][1]["result"]["data"] = "different"
    elif damage == "missing":
        raw["messages"].pop(-2)
    else:
        raw["tool_calls"][1]["tool_call_id"] = raw["tool_calls"][0]["tool_call_id"]
    with pytest.raises(ValueError):
        _one(raw)

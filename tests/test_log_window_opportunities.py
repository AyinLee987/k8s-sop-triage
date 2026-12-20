"""Historical candidates are necessary conditions only, never reconstructed clock receipts."""

from types import SimpleNamespace

import pytest
from test_log_stages import page, record

from scripts import log_window_opportunities as audit


def _example():
    params, body = page(
        start_time="2025-12-31T23:58:16.849Z", end_time="2025-12-31T23:58:17.301Z", exclude_filter=None
    )
    raw = record((params, body))
    [call] = raw["tool_calls"]
    call["result"]["data"] = body
    reply = raw["messages"][1]
    row = {"state": "empty", "multiple_containers": False, "total": 2000, "losses": {"time": 43}}
    return row, params, call, reply


@pytest.mark.parametrize(
    "start,end,a,b,label",
    [
        (849, 1301, 0, 1000, "short_tail"),
        (849, 999, 0, 0, "disjoint"),
        (0, 999, 0, 0, "short_tail"),
        (849, 1000, 0, 1000, "start_only"),
        (0, 1000, 0, 1000, "whole_seconds"),
    ],
)
def test_hypothetical_clock_groups(start, end, a, b, label):
    assert audit.shape(SimpleNamespace(requested=(start, end), effective=(a, b), disjoint=b < start)) == label


def test_only_time_filtered_empties_are_candidate_receipts():
    row, p, call, reply = _example()
    assert audit.classify(row, p, call, reply) == "empty_after_time"
    row["losses"]["time"] = 0
    assert audit.classify(row, p, call, reply) == "empty_before_time"
    reply["content"] += " changed"
    assert audit.classify(row, p, call, reply) == "echo"


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("state", "omitted", "omitted"),
        ("state", "unverified", "unverified"),
        ("multiple_containers", True, "multiple"),
        ("total", 0, "source_size"),
    ],
)
def test_no_fallback_to_unverified_page(field, value, reason):
    row, p, call, reply = _example()
    row[field] = value
    assert audit.classify(row, p, call, reply) == reason


def test_do_not_evaluate_an_archived_expression():
    row, p, call, reply = _example()
    p["filter"] = ".*"
    assert audit.classify(row, p, call, reply) == "pattern"

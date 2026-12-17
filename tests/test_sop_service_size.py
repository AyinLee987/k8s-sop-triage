"""A long endpoint list should not cost a second call or erase an independent Service field."""

import json
from copy import deepcopy

import pytest
from sop_service_replay import STATES, observe, tools_for

from triage.agents import sop_steps
from triage.tools import MAX_CHARS


def _length(row):
    return len(json.dumps(row, ensure_ascii=False))


@pytest.mark.parametrize(
    "state,diagnosis,support,calls,reads",
    [
        ("healthy", "no_fault_found", "none", 11, 13),
        ("client_only", "undetermined", "none", 8, 9),
        ("redis_target_port", "service_misconfigured", "port", 8, 9),
        ("redis_down", "dependency_down", "zero", 5, 6),
    ],
)
def test_preserve_each_decision_and_price_under_duplicate_endpoint_rows(
    state, diagnosis, support, calls, reads
):
    ordinary, large = (observe(state, m) for m in ("plain", "large"))
    for item in (ordinary, large):
        assert (item["diagnosis"], item["support"]) == (diagnosis, support)
        assert (item["tool_calls"], item["reads"]) == (calls, reads)
    assert large["redis_service_chars"] <= 200
    assert (large == ordinary) == (state == "redis_down")


@pytest.mark.parametrize("mode", ["wrong_object", "failed"])
@pytest.mark.parametrize("state", STATES)
def test_compaction_cannot_restore_an_absent_service_or_hide_a_workload(state, mode):
    out = observe(state, mode)
    expected = ("dependency_down", "zero") if state == "redis_down" else ("undetermined", "none")
    assert (out["diagnosis"], out["support"]) == expected


@pytest.mark.parametrize("state", ["healthy", "client_only", "redis_target_port"])
def test_preserve_non_list_fields_at_the_exact_serialization_boundary(state):
    def read(limit):
        tools = tools_for(state, "large", limit=limit)
        row = tools.get_service("redis")
        assert len(tools.runner.calls) == 2 and tools.budget.tool_calls == 1
        assert tools.trace.events[0]["chars"] == (limit if row.get("truncated") else _length(row))
        return row

    unbounded = read(100000)
    assert len(unbounded["ready_endpoints"]) == 600 and len(set(unbounded["ready_endpoints"])) == 1
    n = _length(unbounded)
    assert n > MAX_CHARS and read(n) == unbounded
    expected = {k: v for k, v in unbounded.items() if k != "ready_endpoints"}
    expected.update(ready_endpoint_entries=600, ready_endpoints_omitted=True)
    m = _length(expected)
    assert read(n - 1) == read(MAX_CHARS) == read(m) == expected
    assert "redis-0" not in repr(expected)
    too_small = read(m - 1)
    assert too_small["truncated"] and len(too_small["content"]) == m - 1
    assert not sop_steps.service_issues(too_small, "redis")
    assert sop_steps._service_check(unbounded, "redis") == sop_steps._service_check(expected, "redis")


def test_duplicate_request_returns_the_same_compact_fields_from_cache():
    tools = tools_for("healthy", "large")
    row = tools.get_service("redis")
    before = deepcopy(row)
    again = tools.get_service("redis")
    assert again.pop("note") and again == row == before
    assert tools.budget.tool_calls == tools.budget.duplicate_calls == 1 and len(tools.runner.calls) == 2
    assert "ready_endpoints" not in again and again["ready_endpoint_entries"] == 600


@pytest.mark.parametrize(
    "patch",
    [
        {"ready_endpoint_entries": 0},
        {"ready_endpoint_entries": True},
        {"ready_endpoint_entries": -1},
        {"ready_endpoint_entries": "1"},
        {"ready_endpoint_entries": 1.0},
        {"ready_endpoints_omitted": 1},
        {"ready_endpoints_omitted": False},
        {"ready_endpoints": []},
        {"ready_endpoints": None},
        {"ready_endpoints": ["elsewhere"]},
        {"endpoints_error": {"error": "unavailable"}},
    ],
)
def test_mixed_or_malformed_omission_markers_never_prove_availability_or_empty_endpoints(patch):
    row = tools_for("healthy", "large").get_service("redis")
    row.update(patch)
    issues, gaps = sop_steps._service_check(row, "redis")
    assert gaps and not issues

"""Keep a contiguous tail with explicit coverage; never infer a clean run from omitted lines."""

import json
from copy import deepcopy

import pytest
from fake_cluster import NS, FakeCluster
from sop_log_size_replay import STATES, run

from triage.agents import sop_steps
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools, _bounded_reply


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("mode", ["plain", "recent", "older", "giant"])
def test_only_visible_lines_support_the_positive_result(state, mode):
    reference, full = run(state, mode, 100000)
    limited, tools = run(state, mode, 6000)
    assert reference.status == "root_cause_found"
    if mode in ("plain", "recent"):
        assert limited.status == "root_cause_found"
        assert limited.cause_category == reference.cause_category and limited.object == reference.object
        assert limited.evidence == reference.evidence
        assert tools.budget.tool_calls == full.budget.tool_calls
        assert sorted(tools.runner.calls) == sorted(full.runner.calls)
    else:
        assert limited.status == "undetermined"
    markers = [m for m in tools.trace.events if m.get("name") == "get_logs"]
    assert bool([m for m in markers if m.get("omitted_earlier_lines")]) == (mode in ("recent", "older"))
    assert bool([m for m in markers if m.get("truncated")]) == (mode == "giant")
    assert all("lines" not in m and "content" not in m for m in markers)


def _size(row):
    return len(json.dumps(row, ensure_ascii=False))


@pytest.mark.parametrize("n", [1, 2, 9, 10, 11, 21, 60, 100, 101, 200])
@pytest.mark.parametrize("previous", [True, False])
def test_exact_character_boundary_with_quotes_backslashes_unicode_and_control_characters(n, previous):
    lines = [f"{i:03} " + '日志🔧"\\\t\r\x00' * (1 + i % 5) for i in range(n)]
    raw = {"pod": "api", "previous": previous, "lines": lines}
    before = deepcopy(raw)
    options = [raw] + [{**raw, "omitted_earlier_lines": i, "lines": lines[i:]} for i in range(1, n)]
    sizes = [_size(row) for row in options]
    for cap in {0, 1, 200, 6000, *[s + d for s in sizes for d in (0, -1)]}:
        result, length = _bounded_reply("get_logs", raw, cap)
        best = next((row for row, size in zip(options, sizes, strict=True) if size <= cap), None)
        if best is None:
            assert result == {"truncated": True, "content": json.dumps(raw, ensure_ascii=False)[:cap]}
            assert length == cap
        else:
            assert result == best
            assert length == _size(best) <= cap
    assert before == raw


@pytest.mark.parametrize("previous", [True, False])
def test_huge_line_in_the_middle_is_a_hard_boundary_and_cache_keeps_the_omission_count(previous):
    cluster = FakeCluster("healthy")
    bank = cluster.prev_logs if previous else cluster.logs
    pod = "worker-7d4b-a"
    bank[pod] = ["older error", "x" * 7000, "ok", "next"]
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    first = tools.get_logs(pod, previous=previous)
    assert first == {"pod": pod, "previous": previous, "lines": ["ok", "next"], "omitted_earlier_lines": 2}
    assert tools.trace.events[0]["omitted_earlier_lines"] == 2
    again = tools.get_logs(pod, previous=previous)
    assert again.pop("note") and again == first
    assert len(tools.runner.calls) == tools.budget.duplicate_calls == tools.budget.tool_calls == 1


@pytest.mark.parametrize("count", [0, -1, None, True, 1.0, 60, 500, "1"])
def test_omission_count_must_agree_with_the_requested_sixty_line_window(count):
    row = {"pod": "api", "previous": False, "lines": ["ok"], "omitted_earlier_lines": count}
    assert sop_steps._log_lines(row, "api", False) is None


def test_omitted_earlier_lines_are_not_a_complete_health_sample():
    cluster = FakeCluster("healthy")
    cluster.logs["api-6c9f-a"] = ["x" * 7000, "current"]
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    app = sop_steps.collect_app_logs(tools, tools.overview())
    assert not app["error_lines"] and "current" in repr(app["logs"])
    assert len(app["log_gaps"]) == 1 and "1 行" in app["log_gaps"][0]

"""Bound a new read per completed attribution even when a quiet sample is already available."""

from copy import deepcopy

import pytest
from sop_redis_event_replay import tools_for
from sop_redis_peer_replay import CONTROLS, NEW, OLD, SECOND, event, fixture
from sop_redis_received_replay import _TIMINGS, exercise, request
from sop_redis_unread_replay import pair


@pytest.mark.parametrize("case", _TIMINGS)
@pytest.mark.parametrize(("witness", "seen"), [(OLD, SECOND), (SECOND, OLD)])
def test_quiet_and_hidden_error_have_equal_model_input_but_a_single_fresh_read_separates_them(
    case, witness, seen
):
    counts, shown = pair(case, witness, seen)
    other, same = pair("quiet", witness, seen)
    assert shown == same and counts["extra"] == other["extra"] == 1
    assert counts["gained"] == counts["after"] == 1 and not other["after"]
    assert counts["tools"] == other["tools"] == 9 and counts["replies"] == 3


@pytest.mark.parametrize("case", _TIMINGS)
def test_without_a_first_sample_the_position_of_the_error_is_not_identifiable(case):
    first, shown = pair(case, OLD, None)
    second, same = pair(case, SECOND, None)
    assert shown == same and first["extra"] == second["extra"] == 1
    assert first["gained"] == 1 and second["gained"] == 0
    for name in (OLD, SECOND):
        known, _ = pair(case, name, name)
        assert known["before"] == known["after"] == 1 and not known["extra"]


@pytest.mark.parametrize("case", CONTROLS)
def test_controls_with_one_observed_sibling_do_not_change(case):
    counts, _ = pair(case, OLD, SECOND)
    assert counts["extra"] == int(case not in {"same_age", "restart_after", "no_new_time"})
    assert not counts["gained"] and counts["no_change"] == counts["extra"]


@pytest.mark.parametrize("limit", [9, 10])
def test_final_read_respects_original_budget_and_answer(limit):
    counts, _ = pair("same", SECOND, OLD, limit=limit)
    assert counts["tools"] == 9 and counts["extra"] == counts["gained"] == limit - 9


@pytest.mark.parametrize("kind", ["missing", "quiet", "conflict"])
def test_only_one_unread_peer_even_if_another_would_help(kind):
    third = "api-6c9f-z"
    cluster = fixture("quiet", True)
    cluster.pods[third] = deepcopy(cluster.pods[SECOND])
    cluster.pods[third]["metadata"]["name"] = third
    cluster.logs[third] = [event()]
    if kind == "conflict":
        cluster.logs[SECOND] = [event(detail="private-test-only")]
    if kind == "missing":
        del cluster.logs[SECOND]
    result, model, tools = exercise(cluster, [[request(OLD, 0)]], extra=True, duplicates=0)
    assert result.stop_reason == "submitted"
    assert (result.diagnosis.status == "undetermined") == (kind == "conflict")
    assert [cmd[cmd.index("logs") + 1] for cmd in tools.runner.calls if "logs" in cmd and NEW not in cmd] == [
        OLD,
        SECOND,
    ]
    assert "private-test-only" not in repr((result, model.seen, tools.trace.events))
    assert not tools.budget.duplicate_calls


def test_no_followup_if_clock_cost_would_use_another_second(monkeypatch):
    cluster = fixture("second", True)
    tools = tools_for(cluster)
    original = tools.budget.remaining

    def available():
        if any(e.get("name") == "redis_peer_sample" for e in tools.trace.events):
            return 0.9
        return original()

    monkeypatch.setattr(tools.budget, "remaining", available)
    result, _, tools = exercise(cluster, [[request(OLD, 0)]], extra=True, tools=tools)
    assert result.diagnosis.status == "root_cause_found" and result.stop_reason == "submitted"
    assert tools.budget.tool_calls == 9 and not any("logs" in c and SECOND in c for c in tools.runner.calls)
    assert [e["state"] for e in tools.trace.events if e.get("name") == "redis_peer_sample"] == [
        "no_pair",
        "budget",
    ]

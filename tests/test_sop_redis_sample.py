"""A single post-decision read is explicit, bounded, and can miss the second old replica."""

import pytest
from sop_redis_clear_replay import CLEAR, EXITS, WRONG
from sop_redis_peer_replay import CONTROLS, NEW, OLD, PAIRS, SECOND, event, fixture
from sop_redis_sample_replay import run, trial

from triage.agents import CodeSopAgent


@pytest.mark.parametrize("case", PAIRS)
@pytest.mark.parametrize("route", EXITS)
def test_one_read_can_find_the_first_peer_but_not_the_second(case, route):
    row = run(case, route)
    assert row["extra"] == row["tools"] - row["base_tools"] == 1
    assert row["hold"] == row["cited"] == int(case != "second")
    assert row["base_hold"] == 0 and row["secret"] == int(case == "second")


@pytest.mark.parametrize("case", CONTROLS)
def test_no_false_challenge_in_controls(case):
    row = run(case, "direct")
    assert row["extra"] == int(case != "no_new_time")
    assert row["unavailable"] == int(case == "missing")
    assert row["hold"] == row["base_hold"] == 0


def test_read_the_exact_cached_sample_first_even_when_not_the_first_peer():
    row = run("second", "cached")
    assert row["cached"] == row["base_hold"] == row["hold"] == row["cited"] == 1 and not row["extra"]
    assert row["tools"] == row["base_tools"]


def test_skip_without_losing_a_completed_answer_or_crossing_limits():
    c = fixture("same", True)
    a, _, base, _ = trial(c, "direct", False, max_tools=8)
    b, _, tools, events = trial(c, "direct", True, max_tools=8)
    assert a == b and tools.budget.tool_calls == base.budget.tool_calls == 8
    assert len(events) == 1 and events[0]["state"] == "budget"


@pytest.mark.parametrize(
    "case",
    ["no_peer", "no_clock", "foreign", "different_reference", "worker", "unrelated", "clear", "template"],
)
def test_do_not_read_for_ineligible_candidates(case):
    c = fixture("same", True)
    proposal = WRONG
    if case == "no_peer":
        for name in (OLD, SECOND):
            del c.pods[name]
    elif case == "no_clock":
        del c.pods[NEW]["status"]["containerStatuses"][0]["state"]["running"]["startedAt"]
    elif case == "foreign":
        proposal = {**WRONG, "object": {**WRONG["object"], "namespace": "other"}}
    elif case == "different_reference":
        env = c.pods[NEW]["spec"]["containers"][0]["env"]
        env[0]["valueFrom"]["secretKeyRef"]["key"] = "other"
    elif case == "worker":
        c.logs[NEW] = [event(phase="redis_retry")]
    elif case == "unrelated":
        proposal = {**WRONG, "cause_category": "other"}
    elif case == "clear":
        proposal = CLEAR
    else:
        env = c.deploys["api"]["spec"]["template"]["spec"]["containers"][0]["env"]
        env[0]["valueFrom"]["secretKeyRef"]["key"] = "other"
    _, _, tools, events = trial(c, "direct", True, proposal=proposal)
    assert not events
    assert not any("logs" in call and ({OLD, SECOND} & set(call)) for call in tools.runner.calls)


def test_new_log_payload_never_reaches_next_model_or_diagnosis():
    c = fixture("same", True)
    c.logs[OLD] = [event(detail="synthetic-private-marker")]
    result, seen, tools, events = trial(c, "submit", True)
    assert events[0]["state"] == "conflict" and result.diagnosis.status == "undetermined"
    assert "synthetic-private-marker" not in repr((seen, result, tools.trace.events))


def test_reading_remains_explicit():
    assert "read_redis_peer" not in CodeSopAgent(review_redis_auth=True).describe()
    on = CodeSopAgent(read_redis_peer=True).describe()
    assert on["read_redis_peer"] is on["review_redis_auth"] is True
    with pytest.raises(TypeError):
        CodeSopAgent(read_redis_peer=1)

"""Allow a longer log window only if it really contains and agrees with the previous sample."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_worker_sampling_replay import CAUSE, NAMES, SETTING, SLOW
from sop_worker_submission_replay import call, conclusion
from sop_worker_window_replay import BLOCKED, VALID, trial
from test_sop_worker_submission import free_result

from triage.agents.worker_timing import LogWindows


@pytest.mark.parametrize("mode", VALID + BLOCKED)
@pytest.mark.parametrize("index", range(4))
def test_match_overlapping_log_windows(mode, index):
    result, tools = trial(mode, index)
    d = result.diagnosis
    if mode in VALID:
        assert d.cause_category == CAUSE and d.evidence[1] == SETTING
        assert NAMES[0] in d.evidence[0]
    else:
        assert d.status == "undetermined" and not d.object and d.unknowns
    assert tools.budget.model_calls == 3 and tools.budget.tool_calls == len(tools.runner.calls) == 10
    assert result.notes == ["free_investigation", "worker_delay_review"]


@pytest.mark.parametrize("claim", ["clear", "wrong", "pending"])
@pytest.mark.parametrize("mode", VALID)
def test_do_not_invent_a_positive_from_an_unrelated_answer(mode, claim):
    result, _ = trial(mode, 1, claim)
    assert result.diagnosis.status == "undetermined"


def test_larger_limit_with_exact_same_short_window_after_a_handoff():
    extra = call("get_logs", {"pod": NAMES[0], "tail": 61})
    result = free_result(conclusion("delay"), extra)
    assert result.diagnosis.cause_category == CAUSE and NAMES[0] in result.diagnosis.evidence[0]


def _windows():
    return LogWindows(
        {
            "worker_delay_check": {"delay_ms": 10000},
            "logs": {"Deployment/worker": {"pods": [NAMES[0]], "lines": [f"[{NAMES[0]}] {SLOW}"]}},
        },
        NS,
    )


def _reply():
    return {"pod": NAMES[0], "previous": False, "lines": [SLOW]}


@pytest.mark.parametrize(
    "field,value",
    [
        ("pod", NAMES[1]),
        ("previous", True),
        ("previous", 0),
        ("lines", None),
        ("lines", []),
        ("lines", [None]),
        ("lines", ["other"]),
        ("error", "timeout"),
        ("truncated", True),
        ("omitted_earlier_lines", 1),
        ("note", "cached"),
    ],
)
def test_wrong_identity_or_missing_receipt_cannot_be_accepted(field, value):
    window = _windows()
    window.observe({"pod": NAMES[0], "tail": 120}, {**_reply(), field: value})
    assert not window.verified


@pytest.mark.parametrize(
    "older",
    [
        "unparsed",
        '{"phase":"committed"}',
        '{"phase":"committed","elapsed_ms":9999.999}',
        '{"phase":"started","detail":"redis_retry"}',
        '{"phase":"acked","error":"problem"}',
        '{"phase":"committed","elapsed_ms":11000,"event":"started"}',
    ],
)
def test_invalid_or_conflicting_earlier_lines_are_not_support(older):
    window = _windows()
    window.observe({"pod": NAMES[0], "tail": 120}, {**_reply(), "lines": [older, SLOW]})
    assert not window.verified


def test_each_extension_must_match_the_latest_verified_window_not_just_the_initial_sample():
    window = _windows()
    first = {"pod": NAMES[0], "tail": 100}
    older = '{"phase":"claimed"}'
    reply = {**_reply(), "lines": [older, SLOW]}
    original = deepcopy(reply)
    window.observe(first, reply)
    assert reply == original
    window.observe({**first, "tail": 120}, {**_reply(), "lines": ['{"phase":"acked"}', SLOW]})
    assert window.verified == {(NAMES[0], 100)}
    window.observe({**first, "tail": 130}, {**_reply(), "lines": [SLOW, older, SLOW]})
    assert window.verified == {(NAMES[0], 100), (NAMES[0], 130)}

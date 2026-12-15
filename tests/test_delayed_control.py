"""Synthetic interleavings of requests and replies, independent of archive order."""

import pytest
from test_trajectory_review import ARGS, ZERO, log_trace, two_empty

from triage.reviewer import candidate, packet
from triage.trajectory import review


@pytest.mark.parametrize("order", ["serial", "pending", "reversed_replies"])
def test_reopen_requires_a_second_request_after_an_empty_reply_was_visible(order):
    raw = two_empty()
    messages = raw["messages"]
    if order != "serial":
        # Dispatch the second request while the first is outstanding.
        messages[1], messages[2] = messages[2], messages[1]
    if order == "reversed_replies":
        messages[2], messages[3] = messages[3], messages[2]
    trace = review(raw)
    assert trace["state"] == "review"
    first, second = trace["events"]
    assert (first["turn"], first["visible_from"]) == (1, 2 if order == "serial" else 3)
    assert (second["turn"], second["visible_from"]) == (2, 3)
    (finding,) = trace["findings"]
    assert finding["code"] == "empty_logs_exclusion" and finding["calls"] == [1, 2]
    task = packet(trace, "ticket")
    reply = {"digest": task["digest"], "edits": [{"finding": 0, "calls": [1, 2], "decision": "reopen"}]}
    if order == "serial":
        assert finding["action"] == "reopen"
        assert candidate(raw, task, reply)["state"] == "proposed"
    else:
        assert finding["action"] == "check"
        with pytest.raises(ValueError, match="outside allowed scope"):
            candidate(raw, task, reply)


FAILED = ("no_data", {**ARGS, "filter": "null"}, ZERO)
SUCCESS = ("success", ARGS, "visible log line")


@pytest.mark.parametrize("delayed", [False, True])
def test_a_success_sent_before_the_failure_was_visible_is_not_a_retry(delayed):
    raw = log_trace([FAILED], [SUCCESS])
    if delayed:
        messages = raw["messages"]
        messages[1], messages[2] = messages[2], messages[1]
    failure, success = review(raw)["events"]
    assert success["turn"] == 2 and success["visible_from"] == 3
    if delayed:
        assert failure["visible_from"] == 3
        assert failure["follow_up"] is None and "retry_call" not in failure
    else:
        assert failure["visible_from"] == 2
        assert failure["follow_up"] == failure["retry_call"] == 2
        assert failure["retry_visible_from"] == 3


@pytest.mark.parametrize("reverse_archive", [False, True])
@pytest.mark.parametrize("early_exact", [False, True])
def test_same_turn_controls_prefer_first_visible_eligible_reply(reverse_archive, early_exact):
    early_success = SUCCESS if early_exact else ("success", {**ARGS, "limit": 50}, "wider page")
    other = ("success", {**ARGS, "pod_name": "cartservice-y"}, "unrelated")
    raw = log_trace([FAILED], [SUCCESS, early_success], [other])
    # The fixture returns the parallel batch in reverse. Delay only its first request's reply.
    messages = raw["messages"]
    messages[4], messages[5] = messages[5], messages[4]
    if reverse_archive:
        raw["tool_calls"].reverse()
    trace = review(raw)
    assert trace["state"] == "review"
    events = trace["events"]
    assert [e["call"] for e in events] == [1, 2, 3, 4]
    failure, late, early, _ = reversed(events) if reverse_archive else events
    assert (late["turn"], late["visible_from"]) == (2, 4)
    assert (early["turn"], early["visible_from"]) == (2, 3)
    retry = early if early_exact else late
    assert (failure["follow_up"], failure["retry_call"]) == (early["call"], retry["call"])
    assert failure["retry_visible_from"] == retry["visible_from"]
    (finding,) = [f for f in trace["findings"] if f["code"] == "log_parameter_retry"]
    assert finding["calls"] == sorted([failure["call"], retry["call"]])

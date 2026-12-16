"""The viewer shows prior evidence with the new request, never the future reply."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_log_funnel import INCLUDE, POD
from test_log_funnel import page as nonempty
from test_log_stages import TERM, page, record
from test_turn_replay import project

from scripts import trajectory_timeline as timeline
from scripts import turn_replay_repro as repro
from triage import log_retry, trajectory, turn_replay


def observation():
    before = page(20, 0, 0, pod_name=POD)
    params, body = nonempty()
    raw = record(before, (params, "\n" + body))
    raw["tool_calls"][1]["result"].update(status="success", data=body)
    return raw


def test_visible_line_counts_have_their_own_arrival_time():
    raw = observation()
    raw["tool_calls"].reverse()
    current, prior = project(raw)
    assert prior["empty"]["matched"] == 0 and "log_plan" not in prior and "log_reply" not in prior
    assert (prior["turn"], prior["visible_from"], current["turn"], current["visible_from"]) == (1, 2, 2, 3)
    assert current["log_plan"] == {
        "prior": 2,
        "stage": "include",
        "multiple_containers": False,
        "changes": ["filter", "limit"],
        "reason": "possible",
        "bounds": [0, 20],
        "clock": "moving",
        "opaque": False,
    }
    assert current["log_reply"] == {"total": 1200, "shown": 1, "available": 32, "multiple_containers": False}
    raw["tool_calls"][0]["result"] = {"status": "error", "params": {}, "data": "secret"}
    assert project(raw) == [current, prior]
    assert repro.check(raw)["prefix_checks"] == 3


@pytest.mark.parametrize("change", ["id", "status", "return_code", "limit", "torn", "metadata", "name"])
def test_sent_comparison_survives_tampering_with_its_own_reply(change):
    raw = observation()
    first, original = project(raw)
    coordinates = trajectory.review(raw)
    msg = raw["messages"][3]
    if change == "id":
        msg["content"] = msg["content"].replace('"tool_call_id": "1"', '"tool_call_id": "2"')
    elif change == "status":
        msg["status"] = "no_data"
    elif change == "return_code":
        msg["return_code"] = 1
    elif change == "limit":
        msg["content"] = msg["content"].replace('"limit": 1', '"limit": 8')
    elif change == "torn":
        msg["content"] = msg["content"][:-10]
    elif change == "metadata":
        msg["content"] = msg["content"].replace("Excluded: 8", "Excluded: 800")
    else:
        msg["name"] = "other"
    if change == "name":
        # The outer review with mismatched tools withholds the whole trace.
        assert turn_replay.project(raw, trajectory.review(raw)) == {"available": False}
    earlier, changed = turn_replay.project(raw, coordinates)["events"]
    assert earlier == first and changed["log_plan"] == original["log_plan"]
    assert "log_reply" not in changed


def test_no_empty_assumption_on_repeated_text():
    raw = observation()
    msg = raw["messages"][3]
    metadata = msg["content"].split("\n{")[0]
    msg["content"] = metadata + log_retry.REPEAT_TEXT + ":\n\n"
    event = project(raw)[1]
    assert event["log_reply"] == {"repeat_text": True}
    assert "empty" not in event and "repeat_refusal" not in event


def test_empty_reply_and_request_have_separate_counts():
    raw = record(
        page(1199, 0, 0, filter="null", exclude_filter=None),
        page(1217, 0, 0, filter="null", exclude_filter=None, limit=9, start_time="-90"),
    )
    a, b = project(raw)
    assert b["empty"]["total"] == 1217 and "log_reply" not in b
    assert a["empty"]["total"] == 1199 and b["log_plan"]["bounds"] == [0, 0]
    assert b["log_plan"]["reason"] == "same_include"
    assert b["log_plan"]["changes"] == ["start_time", "limit"]
    assert repro.check(raw)["prefix_checks"] == 3


def test_replacing_the_future_must_not_mark_a_previously_unmarked_empty_page(monkeypatch):
    raw = observation()
    original = turn_replay.project

    def leaking(raw, trace):
        projected = original(raw, trace)
        first, current = projected["events"]
        if "log_plan" in current:
            first["used_by"] = current["call"]
        return projected

    monkeypatch.setattr(turn_replay, "project", leaking)
    with pytest.raises(ValueError):
        repro.check(raw)


def test_replacing_own_reply_must_not_change_issue_time_fields(monkeypatch):
    raw = observation()
    original = turn_replay.project

    def leaking(raw, trace):
        projected = original(raw, trace)
        event = projected["events"][1]
        if "log_reply" not in event:
            event.pop("log_plan", None)
        return projected

    monkeypatch.setattr(turn_replay, "project", leaking)
    with pytest.raises(ValueError):
        repro.check(raw)


def test_only_opt_in_query_view_embeds_comparisons(monkeypatch):
    raw = observation()
    monkeypatch.setattr(timeline, "sources", lambda src: [Path("synthetic.json")])
    monkeypatch.setattr(timeline, "read_response", lambda path: deepcopy(raw))
    plain = timeline.collect(None)["runs"][0]["replay"]["events"]
    rich = timeline.collect(None, include_queries=True)["runs"][0]["replay"]["events"]
    assert project(raw) == rich
    assert "log_plan" in rich[1] and "log_reply" in rich[1]
    assert plain == [{k: v for k, v in e.items() if k not in ("log_plan", "log_reply")} for e in rich]
    assert all(
        secret not in json.dumps(rich)
        for secret in (POD, TERM, INCLUDE, "repeat_refusal", "tool_call_id", "exposure")
    )

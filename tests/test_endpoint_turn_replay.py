"""Synthetic EndpointSlice controls at request and reply boundaries. No saved trajectories."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_endpoint_dispatch import CORRECT, FIRST, SECOND, _bad
from test_endpoint_evidence import MEMBERS, ONE, _summary
from test_endpoint_query import ADDRESS, EMPTY, OK, RAW, query
from test_endpoint_retry import FINAL, GUARDED, PARTIAL, PORTS, _record
from test_query_comparison import ITERATE
from test_query_visibility import PRIVATE
from test_trajectory_cost import SECRET
from test_turn_replay import project

from scripts import trajectory_timeline as timeline
from scripts import turn_replay_repro as repro
from triage import trajectory, turn_replay

OFFER = {"action": "offer", "reason": "drop_ip", "controls": [1]}


def test_offer_cannot_see_its_own_reply_later_queries_or_final_answer():
    raw = _record([_bad()], [_bad(SECOND)], [query(MEMBERS, [ONE])])
    alternate = _record([_bad()], [query(SECOND)], [query(CORRECT)])
    alternate["result"] = alternate["messages"][-1]["content"] = PRIVATE
    first, second, last = project(raw)
    changed = project(alternate)
    assert first == changed[0] and "endpoint_plan" not in first
    assert first["endpoint_reply"] == second["endpoint_reply"] == {"issue": "address_index"}
    assert second["endpoint_plan"] == changed[1]["endpoint_plan"] == OFFER
    assert first["visible_from"] == second["turn"] == 2 and second["visible_from"] == 3
    assert changed[1]["endpoint_reply"] == {"issue": "untested_address"}
    assert last["endpoint_reply"] == {"counts": _summary(ONE, target=None)}
    assert project(repro._archive(raw)) == [first, second, last]


@pytest.mark.parametrize(
    "call,reason,issue",
    [
        (query(PARTIAL, err=ITERATE), "unconfirmed_or_multiple", "ambiguous_iteration"),
        (query(GUARDED, err=ITERATE), "unconfirmed_or_multiple", "port_iteration"),
        (query(RAW, EMPTY), "field_omitted", "port_missing"),
        (query(ADDRESS, OK), "readiness_not_filtered", "ready_label"),
        (query(FINAL, PORTS), "character_length", None),
    ],
)
def test_review_is_separate_from_returned_counts_and_errors(call, reason, issue):
    event = project(_record([_bad()], [call]))[1]
    assert event["endpoint_plan"] == {
        "action": "review",
        "reason": reason,
        "controls": [1],
    }
    reply = event["endpoint_reply"]
    if issue is None:
        assert set(reply) == {"counts"}
        assert reply["counts"]["member_rows"] == 0 and reply["counts"]["slices_with_ports"] == 1
    else:
        assert reply["issue"] == issue
    if issue in ("ambiguous_iteration", "port_iteration"):
        assert "counts" not in reply
    if issue == "ready_label":
        assert reply["counts"]["address_entries"] == 1 and reply["counts"]["ready_true"] == 0


@pytest.mark.parametrize("defect", ["version", "echo", "id", "body", "transport"])
def test_bad_reply_neither_supplies_evidence_nor_retracts_an_earlier_offer(defect):
    bad = _bad(SECOND, version="v1") if defect == "version" else _bad(SECOND)
    raw = _record([_bad()], [bad])
    msg = raw["messages"][-2]
    if defect == "echo":
        msg["content"] = msg["content"].replace("peers", "hosts", 1)
    elif defect == "id":
        msg["content"] = msg["content"].replace(msg["tool_call_id"], raw["tool_calls"][0]["tool_call_id"])
    elif defect == "body":
        msg["content"] = msg["content"].rsplit("\n", 1)[0] + "\n" + PRIVATE
    elif defect == "transport":
        msg["return_code"] = 1
    second = project(raw)[1]
    assert second["endpoint_plan"] == OFFER and "endpoint_reply" not in second
    # The archive still contains the intact response, but it is not visible.
    raw["messages"][3]["content"] = PRIVATE
    first, second = project(raw)
    assert "endpoint_reply" not in first and "endpoint_plan" not in second


def test_no_use_of_parallel_delayed_or_duplicate_calls_as_a_repair_opportunity():
    parallel = _record([_bad(), _bad(SECOND)])
    delayed = _record([_bad()], [_bad(SECOND)])
    history = delayed["messages"]
    history[3], history[4] = history[4], history[3]
    assert [(e["turn"], e["visible_from"]) for e in project(delayed)] == [
        (1, 3),
        (2, 3),
    ]
    for raw in (
        parallel,
        delayed,
        _record([_bad()], [_bad(FIRST)]),
        _record([_bad()], [_bad(SECOND), query(CORRECT)]),
    ):
        assert all("endpoint_plan" not in e for e in project(raw))


def test_controls_use_original_coordinates_even_when_archive_order_is_reversed():
    raw = _record([_bad()], [_bad(SECOND)])
    raw["tool_calls"].reverse()
    second, first = project(raw)
    assert first["call"] == 2 and first["turn"] == 1
    assert second["endpoint_plan"] == OFFER | {"controls": [2]}
    trace = trajectory.review(raw)
    raw["messages"][3]["tool_call_id"] = raw["messages"][5]["tool_call_id"]
    assert turn_replay.project(raw, trace) == {"available": False}


def test_prefix_experiment_detects_a_plan_conditioned_on_the_current_reply(monkeypatch):
    raw = _record([_bad()], [_bad(SECOND)], [query(MEMBERS, [ONE])])
    raw["conversation_history"] = deepcopy(raw["messages"])
    counts = repro.check(raw)
    assert counts["prefix_checks"] == counts["turns"] == 4
    assert counts["archive_results_replaced"] == 3 and counts["mixed_turns"] == 2
    original = turn_replay.project

    def leaking(record, trace):
        result = original(record, trace)
        event = result["events"][1]
        if "endpoint_reply" not in event:
            event.pop("endpoint_plan", None)
        return result

    monkeypatch.setattr(turn_replay, "project", leaking)
    with pytest.raises(ValueError):
        repro.check(raw)


def test_only_the_opt_in_timeline_may_expose_sanitized_fields(monkeypatch):
    raw = _record([_bad()], [_bad(SECOND)], [query(FINAL, PORTS)], [query(MEMBERS, [ONE])])
    monkeypatch.setattr(timeline, "sources", lambda src: [Path("synthetic.json")])
    monkeypatch.setattr(timeline, "read_response", lambda path: deepcopy(raw))
    plain = timeline.collect(None, include_queries=False)["runs"][0]["replay"]["events"]
    rich = timeline.collect(None, include_queries=True)["runs"][0]["replay"]["events"]
    assert rich == project(raw)
    assert rich[1]["endpoint_plan"] == OFFER and rich[3]["endpoint_reply"]["counts"]["joint_ready"] == 1
    hidden = {"endpoint_plan", "endpoint_reply", "query_facts"}
    assert plain == [{k: v for k, v in e.items() if k not in hidden} for e in rich]
    for value in (
        SECRET,
        PRIVATE,
        ".items",
        "jq_expr",
        "Cannot index",
        "8080",
        "107",
        "TCP",
    ):
        assert value not in json.dumps(rich)

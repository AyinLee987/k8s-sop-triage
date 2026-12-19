"""Earliest verified tool actions as soon as replies are complete. No synthetic choice."""

import json
from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_drift_observer import _choose, _inspect, _model, _tools
from test_decision_log_time import _time
from test_decision_ports import GUARDED, PARTIAL, _failure
from test_drift_first_verified import _example
from test_drift_verified_prompt import _boundaries
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import drift_stream_replay as playback
from triage import decision_drift
from triage.decision_drift_observer import DriftObserver


def _read(actor, rows, compacted=False):
    def state():
        return actor.current, actor.first_verified, actor.first_issue, actor.observed, actor.active, rows

    before = deepcopy(state())
    result = actor.first_verified_after_replies(rows, compacted=compacted)
    assert state() == before
    return result


@pytest.mark.parametrize("reverse", [True, False])
def test_first_batch_tie_without_the_next_choice(reverse):
    h = _example()["messages"][:-1]
    if reverse:
        h[-2:] = reversed(h[-2:])
    actor = DriftObserver(h[:1], **_ARGS)
    model = _model(h[1])
    _inspect(actor, model)
    _choose(actor, h[:1], model, tools=_tools())
    assert [v["issued"] for v in actor.first_verified] == [2]
    assert _read(actor, h[:-1]) is None
    result = _read(actor, h)
    assert result.keys() == {"through_turn", "first_verified", "replies"}
    assert result["through_turn"] == 1 and result["replies"] == 2
    items = result["first_verified"]
    assert [(v["turn"], v["issued"], v["verified_by"]) for v in items] == [(1, 1, "reply"), (1, 2, "draft")]
    assert "地址字符串" in items[0]["note"] and "第 2 列" in items[1]["note"]
    body = json.dumps(result, ensure_ascii=False)
    assert not any(s in body for s in ("verified_from", "第 2 轮", "request-", "edge-", "boutique", "stderr"))
    items[0]["note"] = "external"
    actor.current.clear()
    assert _read(actor, h)["first_verified"][0]["note"] != "external"
    assert [v["issued"] for v in actor.first_verified] == [2]
    _inspect(actor, _model(_example()["messages"][-1]))
    assert _read(actor, h) is None


def test_no_result_is_different_from_a_valid_empty_result():
    h = _raw([query(ADDRESS)], [_failure(PARTIAL)], [_failure(GUARDED), _time()])["messages"]
    for t, (actor, rows, _) in enumerate(_boundaries(h), 1):
        assert _read(actor, rows[:-1]) is None
        result = _read(actor, rows)
        assert result["through_turn"] == t
        if t < 3:
            assert result["first_verified"] == []
        else:
            assert [v["issued"] for v in result["first_verified"]] == [3, 4]


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "duplicate",
        "wrong_id",
        "compacted",
        "cache",
        "signed",
        "previous",
        "content",
        "marker",
        "null",
    ],
)
def test_a_later_bad_boundary_cannot_return_cached_earlier_results(damage):
    h = _raw([query(IP, err=BAD_IP)], [query(ADDRESS)], [_failure(GUARDED), _time()])["messages"]
    batches = _boundaries(h)
    for t in (1, 2, 3):
        actor, rows, model_input = next(batches)
        result = _read(actor, rows)
        assert [v["issued"] for v in result["first_verified"]] == [1]
        item = result["first_verified"][0]
        assert item["turn"] == 1 and item["verified_by"] == "reply"
        if t > 1:
            assert "该请求的回包" in item["note"] and "本次回包" not in item["note"]
        if t == 2:
            assert model_input is None
            actor.current["events"] = [{"kind": "changed"}]
            actor.first_verified[0]["turn"] = 999
            assert result == _read(actor, rows)
    if damage == "missing":
        rows.pop()
    elif damage == "duplicate":
        rows.append(deepcopy(rows[-1]))
    elif damage == "wrong_id":
        rows[-1]["tool_call_id"] = "unrecognized"
    elif damage == "cache":
        rows[-1]["token_count"] = False
    elif damage == "signed":
        rows[-1]["signature"] = "signed"
    elif damage == "previous":
        rows[0]["content"] = "different"
    elif damage == "content":
        rows[-1]["content"] = [{"text": "private"}]
    elif damage == "marker":
        rows = model_input
    elif damage == "null":
        rows[-3]["content"] = None
    assert _read(actor, rows, compacted=damage == "compacted") is None


@pytest.mark.parametrize("mistake", ["missing", "bool", "order", "count", "unseen", "origin"])
def test_replay_comparison_keeps_first_even_when_a_later_batch_has_a_new_issue(mistake):
    h = _raw([query(ADDRESS)], [query(IP, err=BAD_IP), _time()], [_failure(GUARDED)])["messages"]
    report = decision_drift.locate(h, compacted=False)
    actual = [_read(a, r) for a, r, _ in _boundaries(h)]
    totals = playback.check_batches(actual, report, h)
    assert totals == {
        "complete_batches": 3,
        "no_finding_yet": 1,
        "first_batches": 1,
        "new_first": 0,
        "new_tie": 1,
        "earlier_first": 1,
        "earlier_with_new_issue": 1,
    }
    if mistake == "missing":
        actual.pop()
    elif mistake == "bool":
        actual[0]["through_turn"] = True
    elif mistake == "order":
        actual[2]["first_verified"].reverse()
    elif mistake == "count":
        actual[1]["replies"] = 1
    elif mistake == "unseen":
        actual[0]["first_verified"] = actual[1]["first_verified"]
    elif mistake == "origin":
        actual[1]["first_verified"][0]["verified_by"] = "draft"
    with pytest.raises(ValueError):
        playback.check_batches(actual, report, h)


def test_replay_counts_first_only_once_even_if_another_issue_will_follow():
    h = _raw([query(IP, err=BAD_IP)], [query(ADDRESS)], [_time()])["messages"]
    report = decision_drift.locate(h, compacted=False)
    actual = [_read(a, r) for a, r, _ in _boundaries(h)]
    totals = playback.check_batches(actual, report, h)
    assert totals["new_first"] == 1 and totals["new_tie"] == 0
    assert totals["earlier_first"] == 2 and totals["earlier_with_new_issue"] == 1

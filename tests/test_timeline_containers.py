"""Ordered container evidence belongs to the later receipt only."""

from copy import deepcopy

import pytest
from test_table_container_evidence import _BASE, _query
from test_table_container_retry import _failed
from test_timeline_dispatch import _project, _replay
from test_timeline_tool_coach import _save
from test_tool_localization_query import _raw

from scripts import timeline_dispatch, trajectory_timeline
from triage import tool_checklist


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("queries,coach", [(False, False), (True, False), (False, True), (True, True)])
def test_summary_is_a_distinct_receipt_not_an_earlier_decision_or_a_grade(tmp_path, reverse, queries, coach):
    raw = _raw([_failed(), _failed()], [_query()], [_query(rows=[])])
    if reverse:
        raw["tool_calls"].reverse()
    src = _save(tmp_path, raw)
    args = {"include_queries": queries, "include_coach": coach}
    baseline = trajectory_timeline.collect(src, **args)
    data = trajectory_timeline.collect(src, include_dispatch=True, **args)
    html = trajectory_timeline.render(data)
    assert "containerPick" not in trajectory_timeline.render(baseline)
    assert all(
        s not in html for s in ("private-app", "private-deploy", "tool_call_id", "private:v1", ".metadata.name")
    )
    assert "containerPick" in html
    section = data["runs"][0].pop("dispatch")
    assert data.pop("dispatch") is True and data == baseline
    assert len(section["pairs"]) == 2 and all(p["before"] is None for p in section["pairs"])
    assert section["container_links"] == tool_checklist.inspect(raw)["container_links"]
    first, second = section["container_links"]
    assert first["for_calls"] == ([3, 4] if reverse else [1, 2])
    assert second["for_calls"] == first["for_calls"]
    assert [(x["turn"], x["visible_from"], x["objects"]) for x in (first, second)] == [(2, 3, 1), (3, 4, 0)]
    assert (first["call"], second["call"]) == ((2, 1) if reverse else (3, 4))


def test_presence_or_absence_of_the_second_slot_does_not_change_preceding_cards():
    full = _project(_raw([_failed()], [_query()]))
    sparse = _project(_raw([_failed()], [_query(rows=[{**_BASE, "containers": [_BASE["containers"][0]]}])]))
    assert full.pop("container_links")[0]["second_visible"] == 1
    assert sparse.pop("container_links")[0]["no_second"] == 1
    assert full == sparse
    assert "container_links" not in _project(_raw([_failed(), _query()]))


@pytest.mark.parametrize("turn", [1, 2])
@pytest.mark.parametrize("key", ["response", "count", "invalid_count", "stderr", "tool", "query_facts"])
def test_conflicting_event_cannot_supply_or_receive_a_link(turn, key):
    raw = _raw([_failed()], [_query()])
    replay = _replay(raw)
    event = replay["events"][turn - 1]
    if key in ("response", "tool", "query_facts"):
        del event[key]
    elif key == "count":
        event["query_facts"]["count"] += 1
    elif key == "invalid_count":
        event["query_facts"]["count"] = bool(turn - 1)
    else:
        event["query_facts"][key] = turn != 1
    saved = deepcopy(replay)
    with pytest.raises(ValueError):
        timeline_dispatch.project(raw, replay)
    assert replay == saved

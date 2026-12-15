"""Preserve original grading and anonymous packets when adding local query comparisons."""

import json

import pytest
from test_query_comparison import ITERATE, entry, history
from test_query_visibility import PRIVATE
from test_trajectory_draft import load, prepare_one

from scripts import trajectory_cost, trajectory_timeline
from triage import query_review as qr
from triage import trajectory


def test_comparison_is_linked_locally_without_a_blind_edit(tmp_path):
    raw = history([entry(error=ITERATE)], [entry(expr="changed", rows=2)])
    _, batch, draft = prepare_one(tmp_path, raw)
    group = load(draft.with_name("queries.json"))["groups"][0]
    assert group["later"]["call"] == 2
    text = (batch / "local/queries.md").read_text(encoding="utf8")
    assert "调用 #1" in text and "对照调用 #2" in text and "第 3 轮看到 2 项" in text
    assert PRIVATE not in text and "changed" not in text and ITERATE not in text
    assert not draft.exists() and not load(draft.with_name("baseline.json"))["edits"]
    packet = load(batch / "packets" / f"{draft.parent.name}.json")
    assert packet["trace"]["state"] == "no_flags" and "queries" not in packet["trace"]
    source = tmp_path / trajectory_cost.FILES[0]
    source.write_text(json.dumps(raw), encoding="utf8")
    original = trajectory_timeline.collect(source)
    expanded = trajectory_timeline.collect(source, include_queries=True)
    row = expanded["runs"][0]
    assert expanded["queries"] is True and "queries" not in original
    assert row["events"] == original["runs"][0]["events"] == packet["trace"]["events"]
    assert row["query_facts"] == {"1": {"count": 0, "stderr": True}, "2": {"count": 2, "stderr": False}}
    (item,) = row["findings"]
    assert item["code"] == "query_compare" and item["focus_turn"] == 3
    assert item["calls"] == [1, 2] and item["action"] == "check"
    assert "query_facts" not in original["runs"][0]
    assert PRIVATE not in json.dumps(expanded) and ITERATE not in json.dumps(expanded)


@pytest.mark.parametrize("state", ["mismatch", "conflict", "failed"])
def test_no_late_evidence_when_the_saved_trace_disagrees(state):
    raw = history([entry(error=ITERATE)], [entry(expr="changed", rows=2)])
    trace = trajectory.review(raw)
    assert qr.inspect(raw, trace)
    if state == "mismatch":
        trace["events"][0]["visible_from"] += 1
    elif state == "failed":
        raw["error"] = "failed"
    else:
        raw["conversation_history"] = [dict(m) for m in raw["messages"]]
        raw["conversation_history"][3]["content"] = "{}"
    assert qr.assess(raw, trace) == [] and not qr.inspect(raw, trace)


def test_replay_does_not_expose_partial_or_unlinked_payloads(tmp_path):
    raw = history([entry(error=ITERATE)], [entry(expr="changed", rows=2)])
    raw["tool_calls"][0]["result"]["data"] += "truncated"
    source = tmp_path / trajectory_cost.FILES[0]
    source.write_text(json.dumps(raw), encoding="utf8")
    row = trajectory_timeline.collect(source, include_queries=True)["runs"][0]
    assert "1" not in row["query_facts"]
    assert all("query_count" not in item for item in row["findings"])

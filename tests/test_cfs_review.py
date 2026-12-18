"""A period percentage cannot price a specific request. Keep this check local."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest
from cfs_window_replay import report
from test_timeline_retry_order import run_page
from test_trajectory_review import metric, sidecar_record

from scripts import trajectory_timeline as timeline
from scripts.trajectory_review import prepare
from triage import cfs_review, trajectory
from triage.reviewer import packet

INCIDENT = (
    Path(__file__).resolve().parents[1]
    / "results/alert_triage/sop-lab-3/20261209-015248-BoutiqueSlowRequests/incident.json"
)
BOUND = "cartservice 在 15 秒窗口内被限流周期占比 3/10=30%，因此最多损失30%的墙钟时间。"


def sample(line=BOUND, *readings):
    raw = sidecar_record(*(readings or [metric(3)]))
    raw["result"] = raw["messages"][-1]["content"] = (
        line + "\n" + chr(96) * 3 + "json\n" + raw["result"] + "\n" + chr(96) * 3
    )
    return raw


def inspect(raw):
    return cfs_review.inspect(raw, trajectory.review(raw))


def test_two_schedules_same_counters_and_different_waits():
    counter = report()
    assert counter["same_table"] and counter["cpu_us"] == 585000
    assert counter["prefix_cpu_us"] == 20800 and counter["periods"] == 409
    assert counter["prefix_wait_ms"] == [390, 0] and counter["naive_bound_ms"] == 260


def test_incident_remains_an_abstention_and_note_stays_local(tmp_path):
    raw = json.loads(INCIDENT.read_bytes())
    saved = deepcopy(raw)
    trace = trajectory.review(raw)
    note = cfs_review.inspect(raw, trace)
    assert note == {
        "service": "frontend",
        "window_s": 45,
        "throttled_periods": 81,
        "periods": 409,
        "percent": 20,
        "line": 68,
        "call": 31,
        "visible_from": 16,
        "answer_turn": 19,
    }
    assert raw == saved
    assert trace["state"] == "abstain" and not trace["claims"]
    batch = tmp_path / "review"
    summary = prepare(INCIDENT, batch)
    assert summary["cfs_bound_notes"] == 1 and summary["baseline_edits"] == 0
    shown = (batch / "local/cfs_bound.md").read_text(encoding="utf8")
    assert "81/409" in shown and "第 68 行" in shown and "回包 #31" in shown
    (exported,) = (batch / "packets").iterdir()
    assert json.loads(exported.read_bytes()) == packet(trace, exported.stem)
    assert "cfs_bound" not in exported.read_text(encoding="utf8")
    view = timeline.collect(INCIDENT)
    (row,) = view["runs"]
    assert row["name"] == "incident" and row["state"] == "abstain"
    (hint,) = [item for item in row["findings"] if item["code"] == "cfs_bound"]
    assert hint["focus_turn"] == 19 and hint["calls"] == [31] and hint["action"] == "check"
    page = timeline.render(view)
    assert "告警事件" in page and "FL 学习集" not in page
    for private in ("reasoning_content", "tool_call_id", "260 ms", "rev 22", "01:50:26", "frontend-"):
        assert private not in shown and private not in page


@pytest.mark.parametrize("fragment,turn", [("#incident/cfs", 19), ("#incident/cfs/31", 16)])
def test_local_links_reach_the_inference_or_the_first_visible_receipt(fragment, turn):
    check = "console.log(JSON.stringify([issue.code,turn,run.name,issue.calls,replay]));"
    screen = run_page(timeline.render(timeline.collect(INCIDENT)), check, fragment)
    assert screen == ["cfs_bound", turn, "incident", [31], False]


@pytest.mark.parametrize("name", ["trace.json", "incident.json", "FL08-r1.json"])
def test_named_incident_does_not_allow_arbitrary_sources(tmp_path, name):
    f = tmp_path / name
    f.write_text(json.dumps(sample()), encoding="utf8")
    with pytest.raises(ValueError):
        timeline.collect(f)
    with pytest.raises(ValueError):
        timeline.collect(tmp_path)


def test_use_measured_window_and_one_identifiable_receipt():
    raw = sample(BOUND, metric(3, requested=10))
    note = inspect(raw)
    assert note["window_s"] == 15 and note["percent"] == 30
    assert not inspect(sample(BOUND, metric(3), metric(3)))
    assert not inspect(sample(BOUND, metric(3, namespace="elsewhere")))
    assert not inspect(sample(BOUND, metric(3, window=10)))
    assert not inspect(sample(BOUND, metric(2)))


@pytest.mark.parametrize(
    "line",
    [
        BOUND.replace("cartservice", "frontend"),
        BOUND.replace("3/10", "6/20"),
        BOUND.replace("30%", "31%"),
        BOUND.replace("30%的墙钟时间", "40%的墙钟时间"),
        BOUND.replace("墙钟时间", "周期"),
        BOUND.split("因此")[0],
        "不能认为" + BOUND,
        BOUND + "这个说法成立？",
        "> " + BOUND,
        "~~~\n" + BOUND + "\n~~~",
        BOUND + "\n" + BOUND,
    ],
)
def test_weak_or_ambiguous_mentions_do_not_create_a_note(line):
    assert inspect(sample(line)) is None


def test_reject_hidden_unlinked_and_conflicting_sources():
    raw = sample("private")
    raw["messages"][-1]["reasoning_content"] = BOUND
    assert inspect(raw) is None
    raw = sample()
    raw["messages"][-1]["content"] = "private"
    assert inspect(raw) is None
    raw = sample()
    raw["tool_calls"][0]["result"]["data"] = "not the actual response"
    assert inspect(raw) is None
    raw = sample()
    raw["messages"][1]["tool_call_id"] = "orphan"
    assert inspect(raw) is None

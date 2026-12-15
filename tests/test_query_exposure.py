"""Synthetic costs and classifications. Never read a saved investigation."""

import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest
from test_trajectory_cost import SECRET, fixture, result

from scripts import query_exposure as exposure
from scripts import trajectory_cost

JQ = "kubernetes_jq_query"
TABLE = "kubernetes_tabular_query"


def _record(*, active=True):
    # The shared fixture returns parallel messages in reverse call order.
    turns = [
        [result(name=JQ, size=11), result(name=TABLE, size=7)],
        [result(name=JQ, size=17), result(name=JQ, status="no_data"), result(name=TABLE, status="error")],
        [result(name=JQ, size=4), result(name="kubernetes_count"), result(name="fetch_skill")],
    ]
    raw = fixture(*turns) if active else fixture([result(name="fetch_skill")])
    raw["result"] = raw["messages"][-1]["content"] = json.dumps({"root_causes": []})
    return raw


def _assessments():
    return [
        {
            "call": call,
            "turn": turn,
            "visible_from": turn + 1,
            "kind": kind,
            "category": category,
            "args_valid": category != "unknown",
            "query": SECRET,
            "debug": {"private": SECRET},
        }
        for call, turn, kind, category in (
            (1, 1, "jq", "jq_index"),
            (6, 3, "jq", "unknown"),
            (2, 1, "table", "denied"),
            (3, 2, "jq", "other_stderr"),
        )
    ]


def test_join_by_original_call_keeps_parallel_sizes_and_distinct_counters(monkeypatch):
    raw = _record()
    original = deepcopy(raw)
    usage, costs = trajectory_cost.audit(raw)
    assert [r["call"] for r in costs[:2]] == [2, 1]
    monkeypatch.setattr(exposure, "_assess", lambda *_: _assessments())
    rows = exposure.analyse(raw)
    assert raw == original and trajectory_cost.audit(raw) == (usage, costs)
    assert [(r["call"], r["category"], r["tokens_once"], r["exposure"], r["reused"]) for r in rows] == [
        (1, "jq_index", 11, 33, 22),
        (2, "denied", 7, 21, 14),
        (3, "other_stderr", 17, 34, 17),
        (6, "unknown", 4, 4, 0),
    ]
    assert SECRET not in json.dumps(rows)


@pytest.mark.parametrize(
    "change",
    [
        {"call": 0},
        {"call": -1},
        {"call": 9},
        {"call": True},
        {"call": 1.0},
        {"call": 2},
        {"call": 4},
        {"turn": True},
        {"turn": 2, "visible_from": 3},
        {"visible_from": 3},
        {"visible_from": 2.0},
        {"kind": "table"},
        {"kind": SECRET},
        {"category": SECRET},
        {"args_valid": 1},
    ],
)
def test_conflicts_cannot_shift_cost_to_another_call(monkeypatch, change):
    items = _assessments()
    items[0].update(change)
    monkeypatch.setattr(exposure, "_assess", lambda *_: items)
    with pytest.raises(ValueError):
        exposure.analyse(_record())


@pytest.mark.parametrize("change", ["missing_unknown", "duplicate", "extra", "missing_boolean"])
def test_even_unknown_replies_require_one_complete_assessment(monkeypatch, change):
    items = _assessments()
    if change == "missing_unknown":
        items.pop(1)
    elif change == "duplicate":
        items.append(items[0])
    elif change == "extra":
        items.append(dict(items[1], call=7))
    else:
        del items[1]["args_valid"]
    monkeypatch.setattr(exposure, "_assess", lambda *_: items)
    with pytest.raises(ValueError):
        exposure.analyse(_record())


def test_assessment_cannot_make_a_delayed_reply_appear_immediately(monkeypatch):
    raw = _record()
    trace = exposure.trajectory.review(raw)
    trace["events"][0]["visible_from"] += 1
    monkeypatch.setattr(exposure.trajectory, "review", lambda _: trace)
    monkeypatch.setattr(exposure, "_assess", lambda *_: _assessments())
    with pytest.raises(ValueError):
        exposure.analyse(raw)


def test_offline_cohort_counts_distinct_runs_and_only_recognized_errors(tmp_path, monkeypatch, capsys):
    src = tmp_path / "synthetic"
    src.mkdir()
    for i, name in enumerate(trajectory_cost.FILES):
        (src / name).write_text(json.dumps(_record(active=i < 2)), encoding="utf8")
    (src / "unrelated.json").write_text(SECRET, encoding="utf8")
    monkeypatch.setattr(trajectory_cost, "DEFAULT", src)
    monkeypatch.setattr(
        exposure, "_assess", lambda raw, _: _assessments() if len(raw["tool_calls"]) > 1 else []
    )
    out = tmp_path / "summary.json"
    assert exposure.main(["--out", str(out)]) == 0
    text = out.read_text(encoding="utf8")
    report = json.loads(text)
    assert report["runs"] == 24 and report["status"] == "success"
    assert SECRET not in text + capsys.readouterr().out
    assert set(report["error_categories"]) == {
        "denied",
        "jq_index",
        "jq_iterate",
        "jq_syntax",
        "columns",
        "kind",
        "selector",
    }
    overall = report["all_tools"]
    assert overall["total"] == {"calls": 8, "runs": 2, "tokens_once": 78, "exposure": 184, "reused": 106}
    assert overall["recognized_errors"] == {
        "calls": 4,
        "runs": 2,
        "tokens_once": 36,
        "exposure": 108,
        "reused": 72,
    }
    assert overall["by_category"]["unknown"]["exposure"] == 8
    assert overall["by_category"]["other_stderr"]["exposure"] == 68
    assert overall["by_category"]["empty"]["runs"] == 0
    assert report["tools"][JQ]["recognized_errors"] == overall["by_category"]["jq_index"]
    assert report["tools"][TABLE]["total"] == overall["by_category"]["denied"]
    assert [(r["run"], r["call"], r["visible_from"]) for r in report["error_calls"]] == [
        (Path(filename).stem, call, 2) for filename in trajectory_cost.FILES[:2] for call in (1, 2)
    ]
    with pytest.raises(SystemExit):
        exposure.main(["--out", str(out)])
    assert out.read_text(encoding="utf8") == text
    monkeypatch.setattr(trajectory_cost, "DEFAULT", src / trajectory_cost.FILES[0])
    with pytest.raises(ValueError):
        exposure.reproduce()


def test_reject_before_creating_report_without_exposing_data(tmp_path, monkeypatch, capsys):
    def fail():
        raise ValueError(SECRET)

    monkeypatch.setattr(exposure, "reproduce", fail)
    out = tmp_path / "unverified.json"
    with pytest.raises(SystemExit) as error:
        exposure.main(["--out", str(out)])
    captured = capsys.readouterr()
    assert error.value.code == 2 and not out.exists()
    assert not captured.out and SECRET not in captured.err


def test_standalone_cli_needs_no_installed_packages_or_working_directory(tmp_path):
    cmd = [sys.executable, "-I", "-S", "-B", str(Path(exposure.__file__).resolve()), "--help"]
    help_text = subprocess.run(cmd, cwd=tmp_path, check=True, capture_output=True).stdout
    assert b"--out" in help_text and b"--source" not in help_text

"""Dose experiments must compare like with like, even after a partial run."""

from copy import deepcopy

import pytest
from sop_dose_pairs_replay import cases, row

from triage.experiments.overfit import render_dose_report


@pytest.mark.parametrize("label", list(cases()))
def test_regression_requires_complete_matched_baseline(label):
    rows = cases()[label]
    copy = deepcopy(rows)
    for data in (rows, rows[::-1]):
        text = render_dose_report(data)
        events = [s for s in text.splitlines() if s.startswith("- ")]
        assert len(events) == int(label in {"positive", "real_budget", "repetition"})
        if label == "repetition":
            assert "1/2 次出错" in events[0] and "首次出错在第 2 次" in events[0]
        if label not in {"positive", "real_budget", "repetition", "sibling", "same", "bad_baseline"}:
            assert "没有发现回退" not in text
        assert rows == copy


@pytest.mark.parametrize(
    "stop", ["experiment_cost_limit", "model_invalid_response", "model_usage_unknown", "dry_run_cost_limit"]
)
def test_interrupted_calls_still_cost_money(stop):
    text = render_dose_report([row(0, True), row(10, False, stop_reason=stop)])
    assert "| code | 10 | — | — | 0 | 28 | 0.00042 | 1 |" in text
    assert "没有完整配对" in text


@pytest.mark.parametrize("missing", ["rep", "note_ids", "planned_reps"])
def test_one_sided_metadata_is_not_an_implicit_match(missing):
    zero, bad = [dict(r, planned_reps=1) for r in cases()["positive"]]
    bad.pop(missing)
    assert "没有完整配对" in render_dose_report([zero, bad])


@pytest.mark.parametrize(
    "patch",
    [
        {"grade": {}},
        {"grade": {"correct": 0}},
        {"grade": {"correct": "false"}},
        {"grade": None},
        {"rep": False},
        {"rep": 0},
        {"note_ids": ["x"] * 10},
        {"note_ids": []},
        {"planned_reps": True},
        {"planned_reps": -1},
        {"planned_reps": None},
    ],
)
def test_inconsistent_repetition(patch):
    zero, bad = cases()["positive"]
    assert "没有完整配对" in render_dose_report([zero, dict(bad, **patch)])


def test_even_matched_observations_need_the_planned_count():
    zero, bad = [dict(r, planned_reps=2) for r in cases()["positive"]]
    data = [zero, bad]
    assert "没有完整配对" in render_dose_report(data)
    data.extend([dict(r, rep=2) for r in data])
    assert "2/2 次出错" in render_dose_report(data)
    data[-1]["note_ids"] = data[-1]["note_ids"][::-1]
    assert "没有完整配对" in render_dose_report(data)


def test_isolate_studies_and_arms_without_disclosing_configuration():
    zero, bad = cases()["positive"]
    rows = [zero, bad, dict(zero, study="private-study"), dict(bad, agent={"llm": "private-deployment"})]
    text = render_dose_report(rows)
    assert "private" not in text and "实验分组 2" in text
    assert text.count("1/1 次出错") == 1


def test_regression_uses_first_missed_object_and_symptom_only():
    zero, bad = cases()["positive"]
    bad["grade"]["stopped_at_symptom"] = True
    bad["diagnosis"]["object"] = {"name": "example-pod"}
    assert "对象为 example-pod，停在症状层" in render_dose_report([zero, bad])


@pytest.mark.parametrize("key", ["scenario_kind", "mechanism"])
def test_same_identifier_in_two_different_tasks(key):
    zero, bad = cases()["positive"]
    assert "没有完整配对" in render_dose_report([zero, dict(bad, **{key: "different-task"})])

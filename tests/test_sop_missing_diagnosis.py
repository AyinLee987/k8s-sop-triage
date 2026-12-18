"""A recorded score cannot make an explicitly absent or invalid payload usable."""

from copy import deepcopy

import pytest
from sop_missing_diagnosis_replay import KEEP, MISSING, make, trial

from triage import report
from triage.experiments import overfit


@pytest.mark.parametrize("case", MISSING)
@pytest.mark.parametrize("correct", [True, False])
def test_explicitly_missing_or_broken_diagnoses_do_not_score_or_create_regressions(case, correct):
    record = trial(case, correct)
    assert record["excluded"] == "缺少有效诊断" and not record["graded"]
    assert record["matrix"] and record["dose"] and not record["regression"] and record["cost"]


@pytest.mark.parametrize("case", KEEP)
@pytest.mark.parametrize("correct", [True, False])
def test_keep_grade_only_legacy_records_and_valid_wrong_answers(case, correct):
    record = trial(case, correct)
    assert record["excluded"] is None and record["graded"] and record["cost"]
    assert record["regression"] != correct


@pytest.mark.parametrize("key", ["agent", "trace", "budget", "run_id", "stop_reason", "versions"])
def test_incomplete_raw_runs_are_distinct_from_historical_summaries(key):
    old = make("short_legacy", True)
    assert not report._exclusion(old)
    assert report._exclusion({**old, key: None}) == "缺少有效诊断"


@pytest.mark.parametrize(
    "key,value,reason",
    [
        ("grade", None, "缺少有效评分"),
        ("reset_failure", True, "清理失败"),
        ("env_failure", True, "环境失败"),
        ("stop_reason", "model_http_429", "模型请求中断"),
    ],
)
def test_exclusions_are_not_double_counted(key, value, reason):
    item = make("empty", False)
    assert report._exclusion({**item, key: value}) == reason


def test_disclose_exclusions_without_modifying_input_or_guessing_which_grade_was_right():
    records = [make("string", True), make("array", False)]
    saved = deepcopy(records)
    for text in (report.render(records), overfit.render_dose_report(records)):
        assert "缺少有效诊断 2 次" in text and "0.00084" in text
    assert records == saved

"""Model transport failures must not masquerade as evaluated, wrong diagnoses."""

from copy import deepcopy

import pytest
from sop_dose_pairs_replay import row
from sop_transport_report_replay import CONTROLS, INTERRUPT, execute, trial

from triage import report
from triage.experiments import overfit


@pytest.mark.parametrize("case", INTERRUPT)
def test_report_excludes_unanswered_transport_failures_and_discloses_cost(case):
    result = trial(case)
    assert result["excluded"] == "模型请求中断" and result["one_valid"]
    assert not result["regression"] and not result["mechanism_failed"]
    assert result["grade"] is False and result["missing"] > 0 and result["disclosed"]


@pytest.mark.parametrize("case", CONTROLS)
def test_actual_answers_and_local_limits_still_count(case):
    result = trial(case)
    assert result["excluded"] is None and not result["one_valid"]
    assert result["regression"] == result["mechanism_failed"] == (case not in ("success", "recovered"))


@pytest.mark.parametrize("case", ["retry_deadline", "retry_cap", "child_cap"])
def test_retry_interruption_propagates_to_parent_budget(case):
    record = execute(case)
    assert record["budget"]["model_retry_interrupted"] is True
    assert record["budget"]["model_retry_calls"] == 0
    assert record["budget"]["model_calls"] == (2 if case == "child_cap" else 1)


def test_missing_receipt_alone_does_not_decide_transport_status():
    interrupted = execute("retry_cap")
    local = execute("recovered_then_cap")
    assert interrupted["stop_reason"] == local["stop_reason"] == "max_model_calls"
    assert interrupted["unreported_model_calls"] == local["unreported_model_calls"] == 1
    assert report._exclusion(interrupted) and not report._exclusion(local)
    assert "model_retry_interrupted" not in local["budget"]


@pytest.mark.parametrize(
    "reason",
    ["model_http_4", "model_http_400x", "model_http_999", "max_tool_calls", "max_model_calls", "deadline"],
)
def test_do_not_infer_an_interruption_from_an_ambiguous_legacy_record(reason):
    item = row(0, False, stop_reason=reason, cost_incomplete=True, budget={"model_retry_interrupted": "true"})
    assert report._exclusion(item) is None


def test_aggregate_discloses_interruption_count_in_both_formats_without_editing_history():
    fields = execute("child_cap")
    rows = [row(0, True), row(10, False, **{k: v for k, v in fields.items() if k != "agent"})]
    saved = deepcopy(rows)
    matrix = report.render(rows)
    doses = overfit.render_dose_report(rows)
    assert "模型请求中断 1 次" in matrix and "模型请求中断 1 次" in doses
    assert "USD 0.00043" in matrix and "0.00001" in doses
    assert rows == saved


@pytest.mark.parametrize("old,reason", [("env_failure", "环境失败"), ("reset_failure", "清理失败")])
def test_keep_setup_and_cleanup_as_primary_exclusions(old, reason):
    assert report._exclusion({old: "failed", "stop_reason": "model_http_429"}) == reason

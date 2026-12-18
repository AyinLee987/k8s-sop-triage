"""Coverage and charges are distinct from correctness of completed diagnoses."""

from copy import deepcopy

import pytest
from sop_matrix_report_replay import cases, row

from triage.report import render


@pytest.mark.parametrize("label", list(cases()))
def test_rates_are_per_covered_scenario_and_configuration(label):
    records = cases()[label]
    original = deepcopy(records)
    for rows in [records, records[::-1]]:
        text = render(rows)
        assert original == records
        rates = [r for r in text.splitlines() if r.startswith(("| auth |", "| config |"))]
        assert f"已知费用合计 USD {sum(r['cost_usd'] for r in rows):.5f}" in text
        if label in {"mechanism", "split"}:
            assert len(rates) == 2 and "1/1" in rates[0] and "0/1" in rates[1]
            assert "alpha（dev / auth" in text and "| alpha |" not in text
        elif label in {"model", "dose", "policy", "version", "study"}:
            assert "配置 1" in text and "配置 2" in text
            assert len(rates) == 1 and "1/1" in rates[0] and "0/1" in rates[0]
            assert "mock-a" not in text and "mock-b" not in text and "study-" not in text
        elif label in {"env_only", "non_bool"}:
            assert rates == ["| auth | dev | 1 | — |"]
        elif label in {"control_error", "control_limit", "control_reps"}:
            assert rates == ["| auth | dev | 1 | 0/1 |"] and text.count("status=undetermined") == 1
        elif label == "missing_arm":
            assert rates == ["| auth | dev | 2 | 1/1 | 1/1 |"]
            assert "有效结果的场景为 0/2" in text
        elif label == "mixed_env":
            assert rates == ["| auth | dev | 2 | 1/1 |"] and "有效结果的场景为 1/2" in text
        else:
            assert rates == ["| auth | dev | 1 | 1/1 |"]
            assert text.count("status=undetermined") == int(label == "pending")
            if label == "pending":
                assert "1/1（1 待复核）" in text


def test_intersection_requires_a_diagnosis_for_each_arm():
    code = row()
    rule = row(False, arm="rule", agent={"arm": "rule"})
    rows = [code, rule, dict(code, scenario="beta"), dict(rule, scenario="beta", reset_failure="failed")]
    text = render(rows)
    assert "| auth | dev | 2 | 0/1 | 2/2 |" in text
    assert "共同场景为 alpha。只看这些场景，rule 答对 0/1，code 答对 1/1" in text
    assert "清理失败 1" in text


def test_incomplete_telemetry_is_neither_zero_usage_nor_a_bad_diagnosis():
    r = row()
    for k in ("budget", "usage", "cost_usd"):
        r.pop(k)
    text = render([r])
    assert "| code | 1 | — | — | — | — | — | — |" in text
    assert "| auth | dev | 1 | 1/1 |" in text


def test_unassigned_setup_failure_is_never_attached_to_an_arbitrary_model():
    env = {"scenario": "alpha", "split": "dev", "mechanism": "auth", "arm": "code", "env_failure": "no setup"}
    rows = cases()["model"]
    assert "配置 3" in render([*rows, env])
    assert "配置 1" not in render([rows[0], env])
    assert "配置 2" in render([rows[0], dict(env, dry_run=True)])


@pytest.mark.parametrize("key", ["template", "scenario_kind"])
def test_ambiguous_name_resolves_to_two_scenarios(key):
    text = render([row(), row(False, **{key: "new"})])
    assert "| auth | dev | 2 | 1/2 |" in text


def test_no_grade_never_becomes_a_failure_even_without_diagnostic_payload():
    text = render([{"scenario": "alpha", "arm": "text", "mechanism": "auth", "split": "dev"}])
    assert "缺少有效评分 1" in text and "明细（0 条）" in text and "| auth | dev | 1 | — |" in text

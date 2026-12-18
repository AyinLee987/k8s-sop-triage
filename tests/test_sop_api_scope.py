"""A selector mismatch cannot by itself establish which traffic failed."""

import pytest
from sop_api_scope_replay import EXPLICIT, UNCERTAIN, UNRELATED, compare, trial

from triage.agents import service_route
from triage.schema import Diagnosis


@pytest.mark.parametrize("variant", ["direct", "form"])
@pytest.mark.parametrize("symptom", EXPLICIT)
def test_explicit_route_retains_the_selector_finding(symptom, variant):
    assert compare(symptom, variant) == "located"
    result, tools, _ = trial(symptom, variant, True)
    assert result.notes[-1] == tools.trace.events[-1]["name"] == "recover_api_selector"
    assert result.diagnosis.unknowns and "实际请求" in result.diagnosis.unknowns[0]


@pytest.mark.parametrize("variant", ["direct", "form"])
@pytest.mark.parametrize("symptom", UNCERTAIN)
def test_unknown_route_keeps_evidence_and_requests_one_missing_link(symptom, variant):
    assert compare(symptom, variant) == "check_route"
    result, tools, _ = trial(symptom, variant, True)
    d = result.diagnosis
    assert d.status == "undetermined" and not d.object and d.cause_category == "other"
    assert "Service/api" in d.cause and "目标地址和端口" in d.unknowns[0]
    assert "selector=" in d.evidence[0] and "ready_endpoints=[]" in d.evidence[1]
    assert result.notes[-1] == tools.trace.events[-1]["name"] == "check_api_route"
    assert "recover_api_selector" not in result.notes


@pytest.mark.parametrize("variant", ["direct", "form"])
@pytest.mark.parametrize("symptom", UNRELATED)
def test_unrelated_report_never_inherits_service_root_cause(symptom, variant):
    assert compare(symptom, variant) == "unchanged"


@pytest.mark.parametrize(
    "symptom",
    [
        None,
        {},
        True,
        "APIrequests fail",
        "Service/api 请求失败？",
        "service/api requested",
        "Service/api 请求失败\u200b",
    ],
)
def test_no_keyword_only_matching(symptom):
    assert service_route.scoped(Diagnosis("root_cause_found"), symptom) is None


@pytest.mark.parametrize(
    "mode", ["legacy", "unbound_slice", "log_gap", "healthy", "empty_only", "unbound", "matching_pod"]
)
@pytest.mark.parametrize("symptom", ["API 请求失败", "Service/api 请求失败"])
def test_report_alone_is_never_proof(mode, symptom):
    a, _, _ = trial(symptom, "short", False, mode)
    b, _, _ = trial(symptom, "short", True, mode)
    assert a == b


@pytest.mark.parametrize(
    "variant", ["after_tool", "alternative", "cited", "qualified", "mixed", "second_submit", "raw_disagrees"]
)
def test_no_automatic_downgrade_after_another_action_or_claim(variant):
    a, _, _ = trial("API 请求失败", variant, False)
    b, _, _ = trial("API 请求失败", variant, True)
    assert a == b

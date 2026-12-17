"""Check dependency evidence, selected reads and explicit abstentions with fixed model outputs."""

import json

import pytest
from fake_cluster import NS
from sop_client_replay import MODES, STATES, build, trial

from triage.agents import CodeSopAgent, RuleBaselineAgent, sop_steps
from triage.llm import ChatResult, FakeLLM


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("worker_first", [True, False])
def test_do_not_consult_a_different_workload_for_the_dependency(state, mode, worker_first):
    assert trial(state, mode, worker_first) == {
        "worker": 1,
        "override_visible": 1,
        "read_failure_in_error_lines": 0,
        "unresolved": 1,
        "cleared": 0,
        "calls": 10,
        "models": 1,
    }
    tools = build(state, mode, worker_first)
    d = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert d.object == {"namespace": NS, "name": "worker", "kind": "Deployment"}
    assert d.cause_category == ("dependency_unreachable" if state == "host" else "dependency_auth_failed")
    assert "worker-7d4b-a" in d.evidence[0]


@pytest.mark.parametrize("mode", ["missing", "empty", "oversize", "clean"])
@pytest.mark.parametrize("reply", [None, {"decision": "no_fault"}, {"status": "no_fault_found"}])
def test_healthy_looking_pods_with_unavailable_logs_do_not_clear_the_sample(mode, reply):
    tools = build("healthy", mode, False)
    model = FakeLLM([ChatResult(json.dumps(reply))])
    actor = CodeSopAgent(model) if reply else RuleBaselineAgent()
    d = actor.diagnose("check", NS, tools).diagnosis
    assert d.status == ("no_fault_found" if mode == "clean" else "undetermined")
    if mode != "clean":
        assert "api-6c9f-a" in repr(d.unknowns)
        if reply:
            message = model.seen[-1][-1]["content"]
            assert "未取得全部抽查日志" in message and "没有错误或重试记录" not in message
            assert "<kubectl_failed>" not in message


@pytest.mark.parametrize(
    "patch",
    [
        {"pod": "another"},
        {"previous": True},
        {"previous": 0},
        {"lines": [1]},
        {"lines": None},
        {"error": "kubectl_failed"},
        {"truncated": True},
    ],
)
def test_malformed_log_is_not_used_to_choose_the_client(patch):
    tools = build("host", "clean", False)
    original = tools.get_logs

    def replace(pod, **kwargs):
        if pod == "api-6c9f-a":
            return {"lines": ["ConnectionError"], "pod": pod, "previous": False, **patch}
        return original(pod, **kwargs)

    tools.get_logs = replace
    detail = sop_steps.collect_app_logs(tools, tools.overview())
    assert list(detail["dependency_lines"]) == list(detail["error_lines"]) == ["Deployment/worker"]
    assert len(detail["log_gaps"]) == 1 and "api-6c9f-a" in detail["log_gaps"][0]


def test_dependency_signal_survives_other_log_errors_without_forging_evidence():
    tools = build("host", "clean", False)
    original = tools.get_logs

    def later_noise(pod, **kwargs):
        res = original(pod, **kwargs)
        if pod.startswith("worker-"):
            res = {**res, "lines": [*res["lines"], *(["ERROR missing thumbnail"] * 20)]}
        return res

    tools.get_logs = later_noise
    d = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert "ConnectionError" in d.evidence[0] and "thumbnail" not in repr(d.evidence)
    assert d.cause_category == "dependency_unreachable"


def test_corresponding_positive_decision_is_preserved():
    tools = build("host", "unrelated", False)

    def answer(messages):
        text = messages[-1]["content"]
        assert "REDIS_HOST=redis-primary" in text and "worker-7d4b-a" in text
        return ChatResult(
            json.dumps(
                {
                    "status": "root_cause_found",
                    "object": {"kind": "Deployment", "name": "worker"},
                    "cause_category": "dependency_unreachable",
                    "evidence": ["REDIS_HOST=redis-primary"],
                }
            )
        )

    d = CodeSopAgent(FakeLLM([answer])).diagnose("check", NS, tools).diagnosis
    assert d.status == "root_cause_found" and d.object["name"] == "worker"
    assert tools.budget.model_calls == 1

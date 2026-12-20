"""The selected stream must explain the active branch, including after a model handoff."""

import json
from copy import deepcopy

import pytest
import sop_container_branch as lab
from fake_cluster import NS

from triage.agents import CodeSopAgent, RuleBaselineAgent, sop_steps
from triage.llm import ChatResult, FakeLLM
from triage.tools import _short_overview


@pytest.mark.parametrize("app", ["api", "worker"])
@pytest.mark.parametrize("case", lab.CASES)
@pytest.mark.parametrize("decl", [False, True])
@pytest.mark.parametrize("status", [False, True])
def test_first_decision_about_log_history(app, case, decl, status):
    current = case in ("current", "missing")
    past = case == "business"
    assert lab.trial(app, case, decl, status) == {
        "current": current,
        "previous": past,
        "signal": current,
        "dependency": current,
        "config": past,
        "held": not past and not current,
        "past": past,
    }


@pytest.mark.parametrize("app", ["api", "worker"])
@pytest.mark.parametrize("case", ["helper", "both", "recovered"])
@pytest.mark.parametrize("handoff", [False, True])
@pytest.mark.parametrize("claim", ["config", "clear"])
def test_unknown_cause_survives_direct_and_free_decisions(app, case, handoff, claim):
    c, pod = lab.setup(app, case, True, False)
    answer = {"status": "no_fault_found", "cause_category": "no_fault"}
    if claim == "config":
        answer = {
            "status": "root_cause_found",
            "cause_category": "invalid_config_value",
            "object": {"name": app, "kind": "Deployment", "namespace": NS},
            "evidence": [lab.PAST],
        }
    script = [ChatResult(json.dumps(answer))]
    if handoff:
        script = [
            ChatResult('{"status":"undetermined"}'),
            ChatResult("", [{"id": "report", "name": "submit_diagnosis", "arguments": answer}]),
        ]
    tools = lab.probe(c, pod)
    out = CodeSopAgent(FakeLLM(script)).diagnose("check", NS, tools)
    assert out.diagnosis.status == "undetermined" and out.diagnosis.unknowns
    assert out.stop_reason == "submitted" and tools.budget.model_calls == len(script)
    assert not any("logs" in a for a in tools.runner.calls)
    assert lab.PAST not in repr(out.diagnosis)


@pytest.mark.parametrize("sibling", [True, False])
@pytest.mark.parametrize("reverse", [True, False])
def test_recovered_helper_does_not_hide_a_current_failure_elsewhere(sibling, reverse):
    c, pod = lab.setup("api", "recovered")
    other = next(p for p in c.pods if p != pod and p.startswith("api-" if sibling else "worker-"))
    c.pods[other]["status"]["containerStatuses"][0]["ready"] = False
    c.logs[other] = c.logs[pod]
    if reverse:
        c.pods = dict(reversed(list(c.pods.items())))
    tools = lab.probe(c, pod)
    ab = sop_steps.find_abnormal(tools.overview())[0]
    assert ab.branch == "not_ready" and ab.representative["name"] == other
    evidence = sop_steps.collect_branch_evidence(tools, ab)
    assert evidence["logs"]["pod"] == other and not evidence["logs"]["previous"]


@pytest.mark.parametrize("damage", ["duplicate", "missing", "short", "other", "not_running"])
def test_uncertain_status_does_not_authorize_old_application_logs(damage):
    c, pod = lab.setup("worker", "current")
    p = c.pods[pod]
    statuses = p["status"]["containerStatuses"]
    if damage == "duplicate":
        statuses.append(deepcopy(statuses[1]))
    elif damage == "missing":
        p["spec"]["containers"].append({"name": "another"})
    elif damage == "other":
        statuses[0]["name"] = "unassigned"
    elif damage == "not_running":
        statuses[0]["state"] = {"terminated": {"reason": "Error"}}
    tools = lab.probe(c, pod)
    overview = tools.overview()
    if damage == "short":
        overview = _short_overview(overview)
    ab = sop_steps.find_abnormal(overview)[0]
    ev = sop_steps.collect_branch_evidence(tools, ab)
    assert ev["container_gap"] and "logs" not in ev and "previous_logs" not in ev
    assert all("logs" not in a for a in tools.runner.calls)


@pytest.mark.parametrize("reason,expected", [("ErrImagePull", "image"), ("ContainerCreating", "mount")])
def test_non_log_branches_keep_priority(reason, expected):
    c, pod = lab.setup("worker", "current")
    c.pods[pod]["status"]["containerStatuses"][1].update(ready=False, state={"waiting": {"reason": reason}})
    tools = lab.probe(c, pod)
    ab = sop_steps.find_abnormal(tools.overview())[0]
    assert ab.branch == expected
    assert "container_gap" not in sop_steps.collect_branch_evidence(tools, ab)


def test_a_command_error_event_for_a_helper_is_not_an_application_command_diagnosis():
    c, pod = lab.setup("api", "helper", True, True)
    c._ev(pod, "Failed", "executable file not found for helper")
    d = RuleBaselineAgent().diagnose("check", NS, lab.probe(c, pod)).diagnosis
    assert d.status == "undetermined" and d.unknowns


@pytest.mark.parametrize("case", lab.CASES)
@pytest.mark.parametrize("app", ["worker", "api"])
def test_tool_cost_and_correction_at_the_branch(app, case):
    c, pod = lab.setup(app, case)
    current = case in ("current", "missing")
    for code in (False, True):
        tools = lab.probe(c, pod)
        agent = (
            CodeSopAgent(FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')]))
            if code
            else RuleBaselineAgent()
        )
        agent.diagnose("check", NS, tools)
        expected = 4 if current or case == "business" else 3
        # Dependency follow-up uses four tools and reads both Service and EndpointSlices.
        assert tools.budget.tool_calls == expected + (4 if current and code else 0)
        assert len(tools.runner.calls) == expected + (5 if current and code else 0)
        actions = [e["action"] for e in tools.trace.events if e.get("name") == "log_selection"]
        assert actions == ([] if case == "business" else ["current" if current else "hold"])

"""Only the executable named by the runtime or the selected Python module can support this claim."""

from copy import deepcopy

import pytest
from sop_startup_replay import EXEC, HELD, MODULE, NS, POD, SUPPORTED, run, setup

from triage.agents import sop_steps, worker_startup
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools


@pytest.mark.parametrize("case", SUPPORTED)
@pytest.mark.parametrize("model", [True, False])
def test_both_paths_point_to_the_evidence_on_the_correct_side_of_startup(case, model):
    result, tools = run(case, model)
    assert result.cause_category == "wrong_command" and result.status == "root_cause_found"
    assert result.object == {"kind": "Deployment", "name": "worker", "namespace": NS}
    assert result.evidence[1] == f"Pod/{POD} " + (EXEC if case == "start_error" else MODULE)
    assert tools.budget.tool_calls == 4 and tools.budget.model_calls == int(model)


@pytest.mark.parametrize("case", HELD)
@pytest.mark.parametrize("model", [True, False])
def test_unrelated_errors_do_not_identify_the_configured_worker_command(case, model):
    result, tools = run(case, model)
    assert result.status == "undetermined" and result.unknowns
    assert tools.budget.tool_calls == 4 and tools.budget.model_calls == int(model)


@pytest.mark.parametrize("case", SUPPORTED)
@pytest.mark.parametrize("damage", ["object", "wrong_pod", "module", "no_proof", "no_fault"])
def test_direct_judgment_cannot_substitute_unsupported_or_missing_evidence(case, damage):
    result, tools = run(case, True, damage=damage)
    assert result.status == "undetermined" and result.unknowns and tools.budget.model_calls == 1


def _collect(case):
    tools = ReadOnlyTools(FakeRunner(setup(case).handle), NS, Budget())
    abnormal = sop_steps.find_abnormal(tools.overview())[0]
    return abnormal, deepcopy(sop_steps.collect_branch_evidence(tools, abnormal))


@pytest.mark.parametrize("case", SUPPORTED)
@pytest.mark.parametrize(
    "change",
    [
        "pod",
        "workload",
        "owner",
        "active",
        "restarts",
        "previous",
        "hidden",
        "bad_args",
        "container",
        "ready",
        "mismatch",
    ],
)
def test_no_cross_pod_or_cross_process_matches(case, change):
    ab, ev = _collect(case)
    assert worker_startup.evidence(ab, ev, NS)
    status = ev["pod"]["containers"][0]
    container = ev["workload"]["containers"][0]
    if change == "pod":
        ev["pod"]["name"] = "worker-other"
    elif change == "workload":
        ev["workload"]["kind"] = "Service"
    elif change == "owner":
        ev["pod"]["owner"] = "ReplicaSet/other-xyz"
    elif change == "active":
        status["running_since"] = "2026-01-01T00:00:00Z"
    elif change == "restarts":
        status["restarts"] = False
    elif change == "previous":
        ev["previous_logs"] = {"pod": "peer", "lines": ["python: " + MODULE], "previous": True}
    elif change == "hidden":
        container["entrypoint_hidden"] = True
    elif change == "bad_args":
        container["args"] = ["--other"]
    elif change == "container":
        status["name"] = "other"
    elif change == "ready":
        status["ready"] = True
    else:
        container["command"] = ["python", "-m", "app.worker"]
    saved = deepcopy(ev)
    assert worker_startup.evidence(ab, ev, NS) == []
    assert ev == saved


@pytest.mark.parametrize("change", ["later", "trace", "previous_flag", "exit", "omission", "oom"])
def test_require_an_intact_module_error_without_conflicts(change):
    ab, ev = _collect("command")
    log = ev["previous_logs"]
    status = ev["pod"]["containers"][0]
    if change == "later":
        log["lines"].append("worker started")
    elif change == "trace":
        log["lines"] = ["ModuleNotFoundError: " + MODULE]
    elif change == "previous_flag":
        log["previous"] = False
    elif change == "exit":
        status["last_exit_code"] = True
    elif change == "omission":
        log["omitted_earlier_lines"] = 2
    else:
        status["last_terminated_reason"] = "OOMKilled"
    assert not worker_startup.evidence(ab, ev, NS)


@pytest.mark.parametrize(
    "line",
    [
        "application startup complete",
        '{"event":"committed"}',
        "ValueError: invalid config",
        "python: No module named app.other",
        "Traceback (most recent call last):",
        "worker running",
    ],
)
@pytest.mark.parametrize("before", [False, True])
def test_conflicting_logs_prevent_attribution_even_with_a_matching_error(line, before):
    ab, ev = _collect("command")
    ev["previous_logs"]["lines"].insert(0 if before else 1, line)
    assert not worker_startup.evidence(ab, ev, NS)

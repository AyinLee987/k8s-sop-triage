"""The current template cannot explain an arbitrary container's historical exit."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_oom_replay import ACTIVE, GAPS, LIMITS, PATHS, claim, setup, trial

from triage import pod_memory
from triage.agents import sop_steps
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools, summarize_pod


@pytest.mark.parametrize("app", LIMITS)
@pytest.mark.parametrize("case", ACTIVE + GAPS)
@pytest.mark.parametrize("path", PATHS)
def test_memory_binding_survives_both_submission_paths(app, case, path):
    result, tools, pod = trial(app, case, path)
    d = result.diagnosis
    scoped = case not in ("sidecar_only", "ambiguous")
    assert tools.budget.tool_calls == len(tools.runner.calls) == (4 if scoped else 3)
    assert sum("logs" in a for a in tools.runner.calls) == int(scoped)
    assert tools.budget.model_calls == PATHS.index(path)
    if case in GAPS:
        assert d.status == "undetermined" and d.cause_category == "other" and d.unknowns
        assert d.object is None and "过低" not in d.cause
        if case == "old":
            assert f"limits.memory={LIMITS[app]}" in d.evidence
            assert any(line.startswith("template_memory=") for line in d.evidence)
        if case == "recovered":
            assert "已经就绪" in d.unknowns[0]
    else:
        assert d.status == "root_cause_found" and d.cause_category == "memory_limit_too_low"
        assert d.object == {"kind": "Deployment", "name": app, "namespace": NS}
        assert f"Pod/{pod} container={app}" in d.evidence
        assert f"limits.memory={LIMITS[app]}" in d.evidence
        field = "state" if case == "terminated" else "lastState"
        assert field + ".terminated.reason=OOMKilled" in d.evidence
        assert d.unknowns and "节点" in d.unknowns[0]
    if path != "rule":
        action = "verified" if case in ACTIVE else "unbound"
        assert result.notes.count("memory_review:" + action) == 1
        assert [e["action"] for e in tools.trace.events if e.get("name") == "memory_review"] == [action]


@pytest.mark.parametrize("path", ("code", "handoff"))
@pytest.mark.parametrize("change", ("kind", "name", "namespace", "missing", "limit", "invented", "clear"))
def test_do_not_preserve_or_silently_repair_unsupported_claims(path, change):
    answer = claim("worker")
    if change in ("kind", "name", "namespace"):
        answer["object"][change] = "other"
    elif change == "missing":
        answer["evidence"].pop(0)
    elif change == "limit":
        answer["evidence"][1] = "limits.memory=64Mi"
    elif change == "invented":
        answer["evidence"].append("invented")
    else:
        answer = {"status": "no_fault_found", "cause_category": "no_fault"}
    result, _, _ = trial("worker", "template_sidecar", path, answer)
    assert result.diagnosis.status == "undetermined"
    assert "invented" not in repr(result.diagnosis)
    assert "limits.memory=64Mi" not in result.diagnosis.evidence


@pytest.mark.parametrize("limit", [None, 16, "", "0016Mi", "16", "16Mi\n", "0Mi", "private=xyz", [], {}])
def test_bad_pod_limits_do_not_enter_the_summary(limit):
    cluster, key = setup("worker", "backoff")
    pod = cluster.pods[key]
    pod["spec"]["containers"][0]["resources"]["limits"]["memory"] = limit
    before = deepcopy(pod)
    row = summarize_pod(pod)["containers"][0]
    assert pod == before
    assert "oom_limit" not in row and "active_oom" not in row and "private" not in repr(row)


@pytest.mark.parametrize("tool", ["overview", "get_workload", "get_pod"])
def test_successful_reread_blocks_confirmation_from_older_snapshot(tool):
    cluster, name = setup("worker", "backoff")
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    ab = sop_steps.find_abnormal(tools.overview())[0]
    ev = sop_steps.collect_branch_evidence(tools, ab)
    supported = pod_memory.diagnosis(ab, ev, NS)
    args = {"namespace": NS, "name": name if tool == "get_pod" else "worker"}
    read = {"type": "tool", "name": tool, "args": args, "ok": True}
    result, action = pod_memory.review(supported, supported, ev, NS, [read])
    assert (result.status, action) == ("undetermined", "changed")
    for other in ({**read, "ok": False}, {**read, "args": {**args, "namespace": "elsewhere"}}):
        assert pod_memory.review(supported, supported, ev, NS, [other]) == (supported, "verified")


@pytest.mark.parametrize("path", ("code", "handoff"))
@pytest.mark.parametrize("wait", ("ImagePullBackOff", "ContainerCreating", None))
def test_a_different_branch_does_not_authorize_memory_attribution(path, wait):
    def change(cluster, key):
        row = cluster.pods[key]["status"]["containerStatuses"][0]
        if wait:
            row["state"]["waiting"]["reason"] = wait
        else:
            row.update(state={"running": {}}, restartCount=0, lastState={})

    result, _, _ = trial("api", "backoff", path, amend=change)
    assert result.diagnosis.status == "undetermined"


@pytest.mark.parametrize("path", ("code", "handoff"))
def test_missing_template_proof_does_not_clear_current_crash(path):
    answer = {"status": "no_fault_found", "cause_category": "no_fault"}
    result, _, _ = trial("api", "old", path, answer)
    assert "memory_review:conflict" in result.notes
    assert result.diagnosis.status == "undetermined"


def test_record_an_added_citation_separately_from_a_verified_submission():
    reply = {**claim("worker"), "evidence": ["OOMKilled"]}
    result, _, _ = trial("worker", "backoff", "code", reply)
    assert "memory_review:completed" in result.notes
    assert "limits.memory=16Mi" in result.diagnosis.evidence


@pytest.mark.parametrize("path", PATHS)
def test_pending_restart_beats_recovered_replica_and_sidecar_history(path):
    def recovered(cluster, key):
        peer = next(p for k, p in cluster.pods.items() if k != key and k.startswith("api-"))
        healthy = peer["status"]["containerStatuses"][0]
        healthy.update(restartCount=8, lastState={"terminated": {"reason": "OOMKilled", "exitCode": 137}})
        cluster.pods[key]["status"]["containerStatuses"].append({**healthy, "name": "proxy"})

    result, tools, pod = trial("api", "terminated", path, amend=recovered)
    assert result.diagnosis.status == "root_cause_found"
    assert f"Pod/{pod} container=api" in result.diagnosis.evidence
    assert [e["args"]["pod"] for e in tools.trace.events if e.get("name") == "get_logs"] == [pod]


@pytest.mark.parametrize("app", LIMITS)
@pytest.mark.parametrize("changed", (None, "uid", "limit", "ready"))
def test_handoff_reconciles_actual_followup_read(app, changed):
    def mutate_on_read(cluster, key):
        pod = cluster.pods[key]
        pod["metadata"]["uid"] = "initial"
        handle = cluster.handle

        def handle_next(args):
            if key in args and "pod" in args:
                if changed == "uid":
                    pod["metadata"]["uid"] = "replacement"
                elif changed == "limit":
                    pod["spec"]["containers"][0]["resources"]["limits"]["memory"] = "256Mi"
                elif changed == "ready":
                    pod["status"]["containerStatuses"][0]["ready"] = True
            return handle(args)

        cluster.handle = handle_next

    result, tools, _ = trial(app, "backoff", "handoff", amend=mutate_on_read, reread=True)
    assert tools.budget.tool_calls == len(tools.runner.calls) == 5
    assert result.diagnosis.status == ("undetermined" if changed else "root_cause_found")
    assert ("memory_review:changed" if changed else "memory_review:verified") in result.notes

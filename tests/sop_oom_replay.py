"""Compare diagnosis paths under identical Pod, template and model inputs, without a cluster."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

LIMITS = {"api": "32Mi", "worker": "16Mi"}
ACTIVE = ("backoff", "terminated", "template_sidecar", "status_sidecar")
GAPS = (
    "recovered",
    "starting",
    "other_wait",
    "exit",
    "restarts",
    "old",
    "baseline",
    "no_pod_limit",
    "no_template_limit",
    "mismatch",
    "sidecar_only",
    "ambiguous",
    "duplicate",
    "deleting",
    "no_owner_proof",
)
PATHS = ("rule", "code", "handoff")


def setup(app, case):
    cluster = FakeCluster()
    key = next(k for k in cluster.pods if k.startswith(app + "-"))
    pod = cluster.pods[key]
    cluster.prev_logs[key] = []
    template = cluster.deploys[app]["spec"]["template"]["spec"]["containers"]
    containers = pod["spec"]["containers"]
    statuses = pod["status"]["containerStatuses"]
    status = statuses[0]
    death = {"reason": "OOMKilled", "exitCode": 137}
    status.update(
        restartCount=1,
        ready=False,
        lastState={"terminated": death},
        state={"waiting": {"reason": "CrashLoopBackOff"}},
    )
    for spec in (template[0], containers[0]):
        spec["resources"]["limits"]["memory"] = LIMITS[app]
        spec["resources"]["requests"]["memory"] = LIMITS[app]
    if case == "terminated":
        status["state"] = {"terminated": deepcopy(death)}
    elif case in ("starting", "recovered"):
        status.update(state={"running": {"startedAt": "2026-11-20T10:04:00Z"}}, ready=case == "recovered")
    elif case == "other_wait":
        status["state"]["waiting"]["reason"] = "CreateContainerError"
    elif case == "exit":
        death["exitCode"] = 0
    elif case == "restarts":
        status["restartCount"] = 0
    elif case in ("old", "baseline"):
        baseline = {"api": "192Mi", "worker": "128Mi"}[app]
        template[0]["resources"]["limits"]["memory"] = baseline
        if case == "baseline":
            containers[0]["resources"]["limits"]["memory"] = baseline
    elif case == "no_pod_limit":
        containers[0]["resources"].pop("limits")
    elif case == "no_template_limit":
        template[0]["resources"].pop("limits")
    elif case == "mismatch":
        status["resources"] = {"limits": {"memory": "512Mi"}}
    elif case == "duplicate":
        template.append(deepcopy(template[0]))
    elif case == "deleting":
        pod["metadata"]["deletionTimestamp"] = "2026-11-20T10:05:00Z"
    elif case == "no_owner_proof":
        pod["metadata"]["ownerReferences"][0].pop("controller")
    elif case in ("template_sidecar", "status_sidecar", "ambiguous", "sidecar_only"):
        sidecar = {"name": "proxy", "resources": {"limits": {"memory": "64Mi"}}}
        healthy = {"name": "proxy", "ready": True, "restartCount": 0, "state": {"running": {}}}
        containers.append(deepcopy(sidecar))
        template.insert(0 if case == "template_sidecar" else 1, sidecar)
        if case == "ambiguous":
            statuses.append({**deepcopy(status), "name": "proxy"})
        elif case == "sidecar_only":
            status["name"] = "proxy"
            statuses.append({**healthy, "name": app})
        else:
            statuses.insert(0 if case == "status_sidecar" else 1, healthy)
    elif case != "backoff":
        raise ValueError(case)
    return cluster, key


def claim(app):
    return {
        "status": "root_cause_found",
        "cause_category": "memory_limit_too_low",
        "object": {"kind": "Deployment", "name": app},
        "cause": "内存限制过低",
        "evidence": ["OOMKilled", f"limits.memory={LIMITS[app]}"],
    }


def trial(app, case, path, answer=None, *, amend=None, reread=False):
    cluster, key = setup(app, case)
    if amend:
        amend(cluster, key)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    agent = RuleBaselineAgent()
    if path != "rule":
        reply = answer or claim(app)
        script = [ChatResult(json.dumps(reply))]
        if path == "handoff":
            script = [
                ChatResult('{"status":"undetermined"}'),
                ChatResult("", [{"name": "submit_diagnosis", "id": "done", "arguments": reply}]),
            ]
        if reread:
            script.insert(1, ChatResult("", [{"name": "get_pod", "id": "read", "arguments": {"name": key}}]))
        agent = CodeSopAgent(FakeLLM(script))
    result = agent.diagnose("容器重启", NS, tools)
    if result.stop_reason != "submitted":
        raise ValueError("incomplete trial")
    return result, tools, key


def report():
    table = {}
    for path in PATHS:
        rows = {}
        for group, cases in (("active", ACTIVE), ("insufficient", GAPS)):
            counts = Counter()
            for app, limit in LIMITS.items():
                for case in cases:
                    result, tools, _ = trial(app, case, path)
                    d = result.diagnosis
                    counts["cases"] += 1
                    counts["calls"] += tools.budget.tool_calls
                    counts["held"] += d.status == "undetermined"
                    if d.status == "root_cause_found" and d.cause_category == "memory_limit_too_low":
                        counts["attributed"] += 1
                        counts["cited_expected_limit"] += f"limits.memory={limit}" in d.evidence
            rows[group] = counts
        table[path] = rows
    return table


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))

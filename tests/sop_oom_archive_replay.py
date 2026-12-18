"""Offline OOM branch inspection, not a regrade or a replay of the original model.

Run from the checkout being evaluated with python -B tests/sop_oom_archive_replay.py.
The archives are relative to this script so it can also probe an older checkout.
Only the first Pod query exposing the termination and a Deployment query are used.
The branch candidate is supplied explicitly. Missing owner, container and limit
fields stay missing. A ReplicaSet template is not the current Deployment template.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))

from triage.agents import RuleBaselineAgent, sop_steps
from triage.tools import summarize_pod, summarize_workload

ROOT = Path(__file__).resolve().parents[1] / "results" / "holmes_batch"
# Archive, Deployment candidate, zero-based Pod and Deployment tool call indices.
# R05-r2 has Deployment status only. The two noise trials have no Pod spec.
CASES = (
    ("baseline/R05-r1", "worker", 3, 8),
    ("baseline/R05-r2", "worker", 3, 7),
    ("baseline/R05-r3", "worker", 3, 6),
    ("baseline/G-memory_limit-02-r1", "api", 2, 13),
    ("baseline/G-memory_limit-02-r2", "api", 3, 9),
    ("baseline/G-memory_limit-02-r3", "api", 5, 13),
    ("noise1/R04-r2", "log-shipper", 3, 13),
    ("noise1/R08-r3", "log-shipper", 4, 8),
)


def _calls(path):
    # These archived JSON files put the tool array before the final answer and
    # messages. Stop at its closing line and never parse those later fields.
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line == '    "tool_calls": [\n':
                break
            if not line.startswith(("    ", "{")) or '"result":' in line:
                raise ValueError("unexpected archive header")
        lines = []
        for line in stream:
            if line == "    ],\n":
                return json.loads("[" + "".join(lines) + "]")
            if not line.startswith("        "):
                break
            lines.append(line)
    raise ValueError("missing tool call array")


def _query(call, resource):
    result = call["result"]
    if call["tool_name"] != "kubernetes_jq_query" or result["status"] != "success":
        raise ValueError("missing successful query")
    data = json.loads(result["data"])
    if data["scope"]["resource"] != resource or not data["scope"]["namespace"]:
        raise ValueError("unexpected scope")
    return data["scope"]["namespace"], data["results"]


def _pod(call, name):
    ns, rows = _query(call, "pods")
    (row,) = [r for r in rows if r["name"].startswith(name + "-")]
    status = row.get("status", {})
    states = (
        status.get("containerStatuses") or row.get("containerStatuses") or row.get("statuses") or row["cs"]
    )
    (state,) = states
    last = state.get("lastState", {}).get("terminated", {})
    if (last.get("reason"), last.get("exitCode")) != ("OOMKilled", 137):
        raise ValueError("expected archived OOM sample")
    if type(state.get("ready")) is not bool or type(state.get("restartCount")) is not int:
        raise ValueError("missing container state")
    spec = row.get("spec", row.get("containers", []))
    containers = spec.get("containers", []) if isinstance(spec, dict) else spec
    meta = {
        "name": row["name"],
        "namespace": ns,
        "labels": row.get("labels", {}),
        "ownerReferences": row.get("ownerRefs", row.get("owner", [])),
    }
    pod = summarize_pod(
        {
            "metadata": meta,
            "spec": {"containers": containers},
            "status": {"containerStatuses": states, "phase": row.get("phase", status.get("phase"))},
        }
    )
    current = state["state"]
    if current.get("waiting", {}).get("reason") == "CrashLoopBackOff":
        phase = "backoff"
    elif current.get("terminated", {}).get("reason") == "OOMKilled":
        phase = "terminated_oom"
    elif "running" in current:
        phase = "running"
    else:
        raise ValueError("unexpected current container state")
    return ns, pod, phase, bool(containers)


def _workload(call, name, namespace):
    ns, rows = _query(call, "deployments")
    if ns != namespace:
        raise ValueError("namespace mismatch")
    if len(rows) == 1 and "templateResources" in rows[0]:
        # The query filtered the name but omitted it from its result.
        if name != "api" or 'select(.metadata.name=="api")' not in call["description"]:
            raise ValueError("unscoped template")
        containers = rows[0]["templateResources"]
    else:
        (row,) = [r for r in rows if r.get("name") == name]
        if "spec" in row:
            containers = row["spec"]["template"]["spec"]["containers"]
        elif "containers" in row:
            containers = row["containers"]
        elif "container" in row:
            containers = [row["container"]]
        elif "resources" in row:
            # The projection only recorded containers[0].resources, with no name.
            containers = [{"resources": row["resources"]}]
        else:
            return None, "not_observed"
    workload = summarize_workload(
        {
            "kind": "Deployment",
            "metadata": {"name": name, "namespace": ns},
            "spec": {"template": {"spec": {"containers": containers}}},
        }
    )
    return workload, "named" if all(c.get("name") for c in containers) else "resources_only"


def report():
    rows = {}
    for archive, name, pod_index, deployment_index in CASES:
        calls = _calls(ROOT / (archive + ".json"))
        ns, pod, state, has_spec = _pod(calls[pod_index], name)
        workload, template = _workload(calls[deployment_index], name, ns)
        ab = sop_steps.Abnormal("Deployment", name, sop_steps._branch([pod]), pods=[pod])
        evidence = {
            "branch": ab.branch,
            "workload_ref": f"Deployment/{name}",
            "pod": pod,
            "workload": workload,
        }
        verdict = RuleBaselineAgent()._decide_branch(ab, evidence, ns, None, {})
        rows[archive] = {
            "state": state,
            "ready": pod["ready"],
            "restarts": pod["restarts"],
            "pod_spec": has_spec,
            "pod_owner": bool(pod.get("owner")),
            "template": template,
            "pod_limit_cited": any(line.startswith("limits.memory=") for line in verdict.evidence),
            "pod_named": any(line.startswith("Pod/") for line in verdict.evidence),
            "status": verdict.status,
            "category": verdict.cause_category,
        }
    return rows


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))

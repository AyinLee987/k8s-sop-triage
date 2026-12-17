"""Fixed offline app-config controls. No cluster, network, archived answers or model calls."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner, KubeResult
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

APP = "app-config"
WORKER = "worker-7d4b-a"
APIS = ("api-6c9f-a", "api-6c9f-b")
T0 = "2026-11-20T10:00:00Z"
T1 = "2026-11-20T10:02:00Z"
T2 = "2026-11-20T10:03:00Z"
VALUE = "isolated-stream"
SUPPORTED = ("phase", "event", "offset", "later_metadata")
HELD = (
    "before",
    "equal_api",
    "equal_worker",
    "after",
    "mixed_api",
    "late_api",
    "missing_clock",
    "impossible_worker",
    "ambiguous_offset",
    "created_only",
    "metadata_only",
    "shared",
    "other_key",
    "group",
    "consuming",
    "no_start",
    "missing_log",
    "explicit_worker",
    "explicit_api",
    "wrong_source",
    "partial_rollout",
    "missing_api",
    "oversize",
)


def build(mode):
    if mode not in (*SUPPORTED, *HELD, "unchanged"):
        raise ValueError("unsupported timing control")
    cluster = FakeCluster("healthy")
    data = cluster.configmaps[APP]
    if mode == "other_key":
        data["READ_BLOCK_MS"] = "600"
    elif mode == "group":
        data["CONSUMER_GROUP"] = "other"
    elif mode != "unchanged":
        data["KEY_PREFIX"] = "x" * 2100 if mode == "oversize" else VALUE
    worker = cluster.pods[WORKER]
    worker["metadata"]["creationTimestamp"] = T2

    def running(name):
        return cluster.pods[name]["status"]["containerStatuses"][0]["state"]["running"]

    running(WORKER)["startedAt"] = T0 if mode == "impossible_worker" else T2
    if mode == "missing_clock":
        del running(APIS[0])["startedAt"]
    if mode in ("late_api", "mixed_api"):
        running(APIS[0])["startedAt"] = T2
    if mode == "late_api":
        running(APIS[1])["startedAt"] = T2
    if mode == "missing_api":
        del cluster.pods[APIS[1]]
    if mode == "partial_rollout":
        cluster.deploys["worker"]["status"]["updatedReplicas"] = 0
    cluster.logs[WORKER] = ['{"event":"started"}' if mode == "event" else '{"phase":"started"}']
    if mode == "consuming":
        cluster.logs[WORKER].append('{"phase":"claimed"}')
    if mode == "no_start":
        cluster.logs[WORKER] = ['{"phase":"ready","message":"started"}']
    if mode == "missing_log":
        del cluster.logs[WORKER]
    if mode in ("explicit_worker", "explicit_api", "wrong_source"):
        name = "worker" if mode == "explicit_worker" else "api"
        container = cluster.deploys[name]["spec"]["template"]["spec"]["containers"][0]
        if mode == "wrong_source":
            container["envFrom"] = [{"secretRef": {"name": APP}}]
        else:
            container["env"].append({"name": "KEY_PREFIX", "value": "literal"})
    when = {
        "before": "2026-11-20T09:59:59Z",
        "equal_api": T0,
        "equal_worker": T2,
        "after": "2026-11-20T10:04:00Z",
        "ambiguous_offset": "2026-11-20T10:02:00-00:00",
        "offset": "2026-11-20T18:02:00+08:00",
    }.get(mode, T1)
    tree = {"f:data": {"f:KEY_PREFIX": {}}}
    if mode == "shared":
        tree["f:data"]["f:OTHER"] = {}
    if mode == "metadata_only":
        tree = {"f:metadata": {"f:labels": {}}}

    def handle(args):
        if APP not in args or "configmap" not in args:
            return cluster.handle(args)
        meta = {
            "name": APP,
            "namespace": NS,
            "creationTimestamp": T1 if mode == "created_only" else "2026-10-01T00:00:00Z",
        }
        if "--show-managed-fields" in args and mode != "created_only":
            entry = {
                "apiVersion": "v1",
                "operation": "Update",
                "fieldsType": "FieldsV1",
                "fieldsV1": tree,
                "time": when,
                "manager": "synthetic",
            }
            meta["managedFields"] = [entry]
            if mode == "later_metadata":
                meta["managedFields"].append(
                    {
                        **entry,
                        "manager": "labels",
                        "time": "2026-11-20T11:00:00Z",
                        "fieldsV1": {"f:metadata": {"f:labels": {}}},
                    }
                )
        row = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta, "data": data}
        return KubeResult(True, json.dumps(row))

    return ReadOnlyTools(FakeRunner(handle), NS, Budget())


def run(mode, *, model=False):
    tools = build(mode)
    proposed = {
        "status": "root_cause_found",
        "cause_category": "config_drift",
        "object": {"kind": "ConfigMap", "name": APP, "namespace": NS},
        "evidence": [f"KEY_PREFIX: tiktok-lab -> {VALUE}"],
    }
    fixed = FakeLLM([ChatResult(json.dumps(proposed))])
    actor = CodeSopAgent(fixed) if model else RuleBaselineAgent()
    decision = actor.diagnose("check", NS, tools).diagnosis
    return decision, tools


def report():
    out = {}
    for group, modes in (("supported", SUPPORTED), ("insufficient", HELD), ("baseline", ("unchanged",))):
        for model in (False, True):
            stats = Counter(cases=len(modes))
            for mode in modes:
                decision, tools = run(mode, model=model)
                stats["drift"] += (
                    decision.status == "root_cause_found" and decision.cause_category == "config_drift"
                )
                stats["unknown"] += decision.status == "undetermined"
                stats["cleared"] += decision.status == "no_fault_found"
                stats["tools"] += tools.budget.tool_calls
                stats["reads"] += len(tools.runner.calls)
                stats["models"] += tools.budget.model_calls
            out[group + ("_code" if model else "_rule")] = stats
    return out


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))

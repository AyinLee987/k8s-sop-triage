"""Reproduce divergent reads by the diagnosis and experiment harness in memory."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.lifecycle import Lifecycle
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

LABEL = "kubernetes.io/service-name"
CONTROLS = ("empty", "zero", "one", "no_slices", "mixed", "legacy")
DAMAGED = (
    "missing",
    "null",
    "bad_item",
    "missing_array",
    "null_array",
    "bad_member",
    "conditions",
    "ambiguous",
    "numeric",
    "string",
    "missing_ready",
    "wrong_kind",
    "namespace",
    "label",
    "foreign_owner",
    "deleted",
    "continued",
    "remaining",
    "list_kind",
    "late_bad",
    "deleted_service",
    "bad_owner_uid",
    "bad_ref",
    "bad_addresses",
    "no_address",
)


def service_resource(cluster):
    obj = cluster._service_obj("api")
    obj.update(
        apiVersion="v1", metadata={"namespace": NS, "name": "api", "uid": "svc-a", "resourceVersion": "123"}
    )
    return obj


def page(mode):
    ep = {
        "conditions": {"ready": True},
        "addresses": ["10.0.0.2"],
        "targetRef": {"name": "api-6c9f-a", "namespace": NS},
    }
    meta = {
        "namespace": NS,
        "name": "api-sim",
        "uid": "slice-a",
        "labels": {LABEL: "api"},
        "ownerReferences": [
            {"kind": "Service", "apiVersion": "v1", "name": "api", "uid": "svc-a", "controller": True}
        ],
    }
    item = {"apiVersion": "discovery.k8s.io/v1", "kind": "EndpointSlice", "metadata": meta, "endpoints": [ep]}
    data = {"apiVersion": "v1", "kind": "List", "metadata": {}, "items": [item]}
    if mode == "zero":
        ep["conditions"]["ready"] = False
    if mode == "empty":
        item["endpoints"] = []
    if mode == "no_slices":
        data["items"] = []
    if mode == "mixed":
        item["endpoints"].append({"conditions": {"ready": False}})
    if mode == "missing":
        del data["items"]
    if mode == "null":
        data["items"] = None
    if mode == "bad_item":
        data["items"] = [None]
    if mode == "missing_array":
        del item["endpoints"]
    if mode == "null_array":
        item["endpoints"] = None
    if mode == "bad_member":
        item["endpoints"] = [None]
    if mode == "conditions":
        ep["conditions"] = None
    if mode == "ambiguous":
        ep["conditions"]["ready"] = None
    if mode == "numeric":
        ep["conditions"]["ready"] = 1
    if mode == "string":
        ep["conditions"]["ready"] = "false"
    if mode == "missing_ready":
        ep["conditions"] = {}
    if mode == "wrong_kind":
        item["kind"] = "Endpoints"
    if mode == "namespace":
        meta["namespace"] = "foreign"
    if mode == "label":
        meta["labels"][LABEL] = "other"
    if mode == "foreign_owner":
        meta["ownerReferences"][0]["name"] = "redis"
    if mode == "bad_owner_uid":
        meta["ownerReferences"][0]["uid"] = "old-service"
    if mode == "deleted":
        meta["deletionTimestamp"] = "2026-01-01T00:00:00Z"
    if mode == "continued":
        data["metadata"]["continue"] = "more"
    if mode == "remaining":
        data["metadata"]["remainingItemCount"] = 2
    if mode == "list_kind":
        data["kind"] = "PodList"
    if mode == "late_bad":
        data["items"].append({"endpoints": [{}]})
    if mode == "bad_ref":
        ep["targetRef"]["namespace"] = "foreign"
    if mode in ("bad_addresses", "no_address"):
        del ep["targetRef"]
        ep["addresses"] = [False] if mode == "bad_addresses" else []
    return data


def handle_for(mode):
    cluster = FakeCluster("healthy")

    def handle(args):
        if mode != "legacy":
            if "service" in args and "api" in args:
                obj = service_resource(cluster)
                if mode == "deleted_service":
                    obj["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
                return cluster._json(obj)
            if "endpointslices" in args and f"{LABEL}=api" in args:
                return cluster._json(page(mode))
        return cluster.handle(args)

    return handle


def observe(mode):
    result = {}
    for name in ["rule", "code"]:
        runner = FakeRunner(handle_for(mode))
        tools = ReadOnlyTools(runner, NS, Budget())
        agent = (
            RuleBaselineAgent()
            if name == "rule"
            else CodeSopAgent(FakeLLM([ChatResult('{"decision":"no_fault"}')]))
        )
        try:
            diagnosis = agent.diagnose("synthetic", NS, tools).diagnosis
            result[name] = (
                diagnosis.cause_category if diagnosis.status == "root_cause_found" else diagnosis.status
            )
        except (TypeError, AttributeError):
            result[name] = "crash"
        result[name + "_reads"] = len(runner.calls)
    result["harness"] = Lifecycle(FakeRunner(handle_for(mode)), NS, ".")._endpoints_ready("api")
    return result


if __name__ == "__main__":
    print(json.dumps({m: observe(m) for m in (*DAMAGED, *CONTROLS)}, sort_keys=True))

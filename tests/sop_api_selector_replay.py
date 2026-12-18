"""Paired, deterministic J3 replies. All identifiers and objects are local fixtures."""

from __future__ import annotations

import json
import sys
from inspect import signature
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster
from sop_slice_readiness_replay import LABEL, page, service_resource

from triage.agents import CodeSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

DECISION = {"decision": "no_fault"}
CLEAR = {"status": "no_fault_found", "cause_category": "no_fault"}
GENUINE = ("original", "alternate", "reversed", "three", "number_port")
CONTROLS = (
    "legacy",
    "healthy",
    "empty_only",
    "overview_partial",
    "uid",
    "version",
    "deleting",
    "unbound",
    "missing_labels",
    "missing_namespace",
    "missing_pod",
    "matching_pod",
    "repeated_pod",
    "not_current",
    "unstable",
    "deployment",
    "port",
    "different_view",
    "selector_set",
    "other_service",
    "ready_member",
    "not_ready_member",
    "unbound_slice",
    "empty_list",
    "slice_owner",
    "continued",
    "slice_twice",
    "unusual_label",
    "log_gap",
    "config",
    "other_port",
)


def handle_for(mode):
    cluster = FakeCluster("healthy" if mode in ("healthy", "empty_only") else "selector")
    if mode == "alternate":
        cluster.service_selector = {"app": "api-canary"}
    if mode == "unusual_label":
        cluster.service_selector = {"app": "bad selector"}
    if mode == "selector_set":
        cluster.service_selector = {"app": "api-v2", "second": "x"}
    if mode == "other_service":
        cluster.services["redis"]["ports"][0]["targetPort"] = 6380
    if mode == "number_port":
        cluster.services["api"]["ports"][0]["targetPort"] = 8000
    if mode == "other_port":
        cluster.services["api"]["ports"][0]["targetPort"] = 9000
    if mode == "config":
        cluster.configmaps["app-config"]["KEY_PREFIX"] = "different"
    if mode == "log_gap":
        del cluster.logs["api-6c9f-a"]

    if mode == "three":
        extra = json.loads(json.dumps(cluster.pods["api-6c9f-a"]))
        extra["metadata"]["name"] = "api-6c9f-c"
        cluster.pods["api-6c9f-c"] = extra
        cluster.logs["api-6c9f-c"] = list(cluster.logs["api-6c9f-a"])

    def handle(args):
        reply = cluster.handle(args)
        if mode == "legacy":
            return reply
        if "deployments,statefulsets,pods,services" in args:
            body = json.loads(reply.stdout)
            body.update(kind="List", apiVersion="v1", metadata={})
            items = body["items"]
            for i, o in enumerate(items):
                o["metadata"].update(namespace=NS, uid=f"obj-{i}")
                k = o["kind"]
                o["apiVersion"] = "apps/v1" if k in ("Deployment", "StatefulSet") else "v1"
                if k == "Service" and o["metadata"]["name"] == "api":
                    o.update(service_resource(cluster))
                if k == "Pod":
                    o["status"]["conditions"] = [{"type": "Ready", "status": "True"}]
            deploy = next(x for x in items if x["kind"] == "Deployment" and x["metadata"]["name"] == "api")
            deploy["spec"]["template"]["metadata"] = {"labels": {"app": "api"}}
            pod = next(x for x in items if x["kind"] == "Pod" and x["metadata"]["labels"]["app"] == "api")
            if mode == "three":
                deploy["spec"]["replicas"] = 3
                deploy["status"].update(readyReplicas=3, availableReplicas=3, updatedReplicas=3)
            if mode == "reversed":
                items.reverse()
            if mode == "overview_partial":
                body["metadata"]["continue"] = "more"
            if mode == "missing_namespace":
                del pod["metadata"]["namespace"]
            if mode == "missing_labels":
                del pod["metadata"]["labels"]
            if mode == "missing_pod":
                items.remove(pod)
            if mode == "matching_pod":
                pod["metadata"]["labels"]["app"] = "api-v2"
            if mode == "repeated_pod":
                items.append(pod)
            if mode == "not_current":
                pod["metadata"]["deletionTimestamp"] = "2026-10-01T00:00:00Z"
            if mode == "unstable":
                pod["status"]["conditions"][0]["status"] = "False"
            if mode == "deployment":
                deploy["spec"]["selector"]["matchLabels"]["app"] = "other"
            if mode == "port":
                pod["spec"]["containers"][0]["ports"][0]["containerPort"] = 9000
            return cluster._json(body)
        if "service" in args and "api" in args:
            obj = service_resource(cluster)
            if mode == "uid":
                obj["metadata"]["uid"] = "new-svc"
            if mode == "version":
                obj["metadata"]["resourceVersion"] = "124"
            if mode == "deleting":
                obj["metadata"]["deletionTimestamp"] = "2026-10-01T00:00:00Z"
            if mode == "unbound":
                del obj["metadata"]["uid"]
            if mode == "different_view":
                obj["spec"]["selector"] = {"app": "outdated"}
            return cluster._json(obj)
        if "endpointslices" in args and f"{LABEL}=api" in args:
            data = page(
                "one"
                if mode in ("ready_member", "healthy")
                else "zero"
                if mode == "not_ready_member"
                else "empty"
            )
            item = data["items"][0]
            if mode == "unbound_slice":
                del item["metadata"]["ownerReferences"]
            if mode == "slice_owner":
                item["metadata"]["ownerReferences"][0]["uid"] = "old"
            if mode == "continued":
                data["metadata"]["continue"] = "more"
            if mode == "empty_list":
                data["items"] = []
            if mode == "slice_twice":
                data["items"].append(item)
            return cluster._json(data)
        return reply

    return handle


def run(mode, reply, enabled, *, script=None, limit=6000, symptom="API requests fail"):
    opts = (
        {"recover_api_service": enabled} if "recover_api_service" in signature(CodeSopAgent).parameters else {}
    )
    model = FakeLLM(script or [ChatResult(reply if isinstance(reply, str) else json.dumps(reply))])
    tools = ReadOnlyTools(FakeRunner(handle_for(mode)), NS, Budget(), max_chars=limit)
    agent = CodeSopAgent(model, **opts)
    result = agent.diagnose(symptom, NS, tools)
    return result, tools, model


def paired(mode, reply, symptom="API requests fail"):
    base, left, original = run(mode, reply, False, symptom=symptom)
    new, right, model = run(mode, reply, True, symptom=symptom)
    assert original.seen == model.seen
    assert sorted(left.runner.calls) == sorted(right.runner.calls)
    assert (left.budget.tool_calls, left.budget.model_calls) == (
        right.budget.tool_calls,
        right.budget.model_calls,
    )
    d = new.diagnosis
    return {
        "changed": base != new,
        "clear": d.status == "no_fault_found",
        "located": d.status == "root_cause_found"
        and d.cause_category == "service_misconfigured"
        and d.object == {"kind": "Service", "name": "api", "namespace": NS}
        and len(d.evidence) >= 3,
        "calls": right.budget.tool_calls,
        "reads": len(right.runner.calls),
        "model": right.budget.model_calls,
    }


def collect():
    return {m: [paired(m, x) for x in (DECISION, CLEAR)] for m in GENUINE + CONTROLS}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))

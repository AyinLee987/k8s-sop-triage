"""Compare synthetic SOP outputs. Run in an isolated interpreter in a trusted project checkout."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    # Allow the same probe to be run on separately checked out revisions.
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster

from triage.agents import RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import MAX_CHARS, ReadOnlyTools

STATES = ("healthy", "client_only", "redis_target_port", "redis_down")
MODES = ("plain", "large", "wrong_object", "failed")


def tools_for(state, mode, *, limit=MAX_CHARS):
    cluster = FakeCluster("healthy" if state == "client_only" else state)
    if state == "client_only":
        cluster._clients_lose_redis()

    def handle(args):
        if "service" in args and "redis" in args:
            if mode == "wrong_object":
                return cluster._json(cluster._service_obj("api"))
            if mode == "failed":
                return cluster._notfound("service", "redis")
        reply = cluster.handle(args)
        if mode == "large" and "endpointslices" in args and "kubernetes.io/service-name=redis" in args:
            page = json.loads(reply.stdout)
            # Duplicate slice rows within a single list response. Identity,
            # readiness, addresses and target ports stay unchanged. No new Pods.
            page["items"] *= 600
            return cluster._json(page)
        return reply

    return ReadOnlyTools(FakeRunner(handle), NS, Budget(), max_chars=limit)


def observe(state, mode):
    tools = tools_for(state, mode)
    outcome = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    cause = outcome.cause_category if outcome.status == "root_cause_found" else outcome.status
    object_ = outcome.object or {}
    first = outcome.evidence[0] if outcome.evidence else ""
    support = "none"
    if (
        outcome.status == "root_cause_found"
        and object_.get("namespace") == NS
        and object_.get("name") == "redis"
    ):
        if object_["kind"] == "StatefulSet" and first.startswith("statefulset/redis desired=0 "):
            support = "zero"
        elif object_["kind"] == "Service":
            if first.startswith("service/redis targetPort=6380（"):
                support = "port"
            elif first.startswith("service/redis selector="):
                support = "selector"
    reads = tools.runner.calls
    observed = [
        e for e in tools.trace.events if e.get("name") == "get_service" and e["args"]["name"] == "redis"
    ]
    return {
        "diagnosis": cause,
        "support": support,
        "tool_calls": tools.budget.tool_calls,
        "reads": len(reads),
        "redis_service_chars": observed[0]["chars"] if observed else None,
    }


def report():
    return {mode: {state: observe(state, mode) for state in STATES} for mode in MODES}


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))

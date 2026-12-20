"""Exercise the local SOP with a second container, fixed commands and a scripted model reply."""

from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from itertools import product

from fake_cluster import NS, FakeCluster

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.redecision import require
from triage.tools import ReadOnlyTools

VALUES = {"REDIS_HOST": "redis-primary", "REDIS_PASSWORD": "test-unpublished-secret", "REDIS_PORT": "12000"}


def cluster(app, key, direct, spec_first=False, status_first=False):
    c = FakeCluster("healthy")
    pod = next(x for x in c.pods if x.startswith(app + "-"))
    p = c.pods[pod]
    containers = c.deploys[app]["spec"]["template"]["spec"]["containers"]
    statuses = p["status"]["containerStatuses"]
    statuses.append({**deepcopy(statuses[0]), "name": "helper"})
    if status_first:
        statuses.reverse()
    containers.append({"name": "helper", "env": [], "image": "metrics:v1"})
    target = containers[0 if direct else 1]
    target["env"] = [e for e in target["env"] if e["name"] != key] + [{"name": key, "value": VALUES[key]}]
    if spec_first:
        containers.reverse()
    p["spec"]["containers"] = deepcopy(containers)
    # Keep the same application log even if the template order changes.
    p["metadata"]["annotations"] = {"kubectl.kubernetes.io/default-container": app}
    code = "AuthenticationError" if key == "REDIS_PASSWORD" else "ConnectionError"
    event = "redis_retry" if app == "worker" else "redis_unavailable"
    c.logs[pod] = [json.dumps({"event": event, "error_type": code}, separators=(",", ":"))]
    return c, pod


def trial(app, key, direct, spec_first, status_first):
    c, _ = cluster(app, key, direct, spec_first, status_first)

    def tools():
        return ReadOnlyTools(FakeRunner(c.handle), NS, Budget())

    rule = RuleBaselineAgent().diagnose("check", NS, tools()).diagnosis
    scripted = FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')])
    result = CodeSopAgent(scripted).diagnose("check", NS, tools()).diagnosis
    require(result.status == "undetermined" and len(scripted.seen) == 1)
    packet = scripted.seen[0][-1]["content"]
    (bundle,) = (json.loads(row) for row in packet.splitlines() if row.startswith("{"))
    (overrides,) = (v for k, v in bundle.items() if k.startswith("客户端是否单独覆盖"))
    require(VALUES["REDIS_PASSWORD"] not in packet + repr(rule))
    target = rule.object or {}
    return {
        "positive": rule.status == "root_cause_found" and target.get("name") == app,
        "held": rule.status == "undetermined",
        "secret": target.get("kind") == "Secret",
        "override": type(overrides) is list and any(v.startswith(key + "=") for v in overrides),
    }


def run():
    results = {"helper": Counter(), "main": Counter()}
    for args in product(("api", "worker"), VALUES, (False, True), (False, True), (False, True)):
        sample = results["main" if args[2] else "helper"]
        sample["cases"] += 1
        sample.update(trial(*args))
    return results


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))

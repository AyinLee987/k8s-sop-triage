"""Change the log default without changing the two streams. No cluster or model calls."""

from __future__ import annotations

import json
from collections import Counter
from itertools import product

from fake_cluster import NS
from sop_container_replay import cluster

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner, KubeResult
from triage.llm import ChatResult, FakeLLM
from triage.redecision import require
from triage.tools import ReadOnlyTools

DEFAULT = "kubectl.kubernetes.io/default-container"


def reader(c, pod, helper, previous=None):
    """Respect -c, otherwise use the annotation or the first declared container."""

    def handle(args):
        if "logs" in args and args[args.index("logs") + 1] == pod:
            p = c.pods[pod]
            default = p["metadata"].get("annotations", {}).get(DEFAULT)
            name = (
                args[args.index("-c") + 1] if "-c" in args else default or p["spec"]["containers"][0]["name"]
            )
            if name == "helper":
                lines = previous if "--previous" in args else helper
                if lines is None:
                    return KubeResult(False, "", "no previous helper", 1)
                return KubeResult(True, "\n".join(lines) + "\n")
            require(name == p["metadata"]["labels"]["app"])
        return c.handle(args)

    return ReadOnlyTools(FakeRunner(handle), NS, Budget())


def trial(app, direct, default, spec_first, status_first):
    c, pod = cluster(app, "REDIS_HOST", True, spec_first, status_first)
    c.pods[pod]["metadata"]["annotations"] = {DEFAULT: default} if default else {}
    helper = ["helper ready"]
    if not direct:
        helper, c.logs[pod] = c.logs[pod], ["service ready"]
    tools = reader(c, pod, helper)
    rule = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    (command,) = (a for a in tools.runner.calls if "logs" in a and pod in a)
    scripted = FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')])
    CodeSopAgent(scripted).diagnose("check", NS, reader(c, pod, helper))
    require(len(scripted.seen) == 1)
    packet = scripted.seen[0][-1]["content"]
    return {
        "named": "-c" in command and command[command.index("-c") + 1] == app,
        "positive": rule.status == "root_cause_found" and (rule.object or {}).get("name") == app,
        "signal": "ConnectionError" in packet,
    }


def run():
    results = {"helper": Counter(), "main": Counter()}
    for app in ("api", "worker"):
        for args in product((False, True), (None, app, "helper"), (False, True), (False, True)):
            sample = results["main" if args[0] else "helper"]
            sample["cases"] += 1
            sample.update(trial(app, *args))
    return results


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))

"""Hold streams fixed. Change which component is unready and whose restart is historical."""

from __future__ import annotations

import json
from collections import Counter
from itertools import product

from fake_cluster import NS
from sop_container_logs import DEFAULT, reader
from sop_container_replay import cluster

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.llm import ChatResult, FakeLLM
from triage.redecision import require

CASES = ("current", "missing", "business", "helper", "both", "recovered")
PAST = "ValueError: invalid value for startup option"


def setup(app, case, spec_first=False, status_first=False):
    c, pod = cluster(app, "REDIS_HOST", True, spec_first, status_first)
    p = c.pods[pod]
    p["metadata"]["annotations"] = {DEFAULT: "helper"}
    rows = {r["name"]: r for r in p["status"]["containerStatuses"]}
    if case != "recovered":
        c.deploys[app]["status"]["readyReplicas"] -= 1
    if case in ("current", "missing"):
        rows[app].update(ready=False)
    if case in ("current", "missing", "recovered", "business"):
        rows["helper"]["restartCount"] = 2
    if case in ("business", "both"):
        rows[app].update(ready=False, restartCount=1, state={"waiting": {"reason": "CrashLoopBackOff"}})
    if case in ("helper", "both"):
        rows["helper"].update(ready=False, restartCount=3, state={"waiting": {"reason": "CrashLoopBackOff"}})
    if case == "helper":
        rows[app]["restartCount"] = 1
    if case != "missing":
        c.prev_logs[pod] = [PAST]
    return c, pod


def probe(c, pod):
    return reader(c, pod, ["helper healthy"], ["helper failed"])


def trial(app, case, spec_first, status_first):
    c, pod = setup(app, case, spec_first, status_first)
    tools = probe(c, pod)
    d = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    calls = [a for a in tools.runner.calls if "logs" in a]
    require(len(calls) <= 1 and all(pod in a and "-c" in a and a[a.index("-c") + 1] == app for a in calls))
    model = FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')])
    CodeSopAgent(model).diagnose("check", NS, probe(c, pod))
    require(len(model.seen) == 1)
    packet = model.seen[0][-1]["content"]
    return {
        "previous": any("--previous" in a for a in calls),
        "current": any("--previous" not in a for a in calls),
        "config": d.cause_category == "invalid_config_value",
        "dependency": d.status == "root_cause_found" and "ConnectionError" in repr(d.evidence),
        "held": d.status == "undetermined",
        "signal": "ConnectionError" in packet,
        "past": PAST in packet,
    }


def run():
    results = {case: Counter() for case in CASES}
    for app, case, decl, status in product(("api", "worker"), CASES, (False, True), (False, True)):
        results[case]["cases"] += 1
        results[case].update(trial(app, case, decl, status))
    return results


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))

"""Check event attribution through both API diagnosis paths with real summarizers and scripted proposals."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_probe_judge_replay import proposal, run
from sop_probe_replay import GROUPS, fixture

from triage.agents import RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools

UID = "mock-private-uid-001"
EARLY = "2026-11-20T17:59:59.999999999+08:00"
TARGET = ("stale", "event_missing", "empty", "sidecar", "no_container", "early", "bad_time")
POD = ("pod_missing", "invalid", "not_controller", "two_owners", "deleting", "bad_creation")


def cases():
    for case in GROUPS["probes"]:
        yield from ((case, key, "valid") for key in ("bound", "offset", "legacy"))
        yield from ((case, key, "warning") for key in TARGET)
        yield from ((case, key, "pod") for key in POD)
        if case == "liveness_storm":
            yield from ((case, "kill_" + key, "killing") for key in TARGET)
        if case == "api_readiness_path":
            yield case, "earlier_process", "warning"
        else:
            yield case, "earlier_process", "valid"


def make(case, change):
    cluster = fixture(case)
    name = proposal(case)["evidence"][0].split(" ", 1)[0].split("/")[1]
    pod = cluster.pods[name]
    if change == "legacy":
        return cluster
    meta = pod["metadata"]
    meta["uid"] = UID
    events = {
        row["reason"]: row
        for row in cluster.events
        if row["involvedObject"]["name"] == name and row["reason"] in ("Unhealthy", "Killing")
    }
    for row in events.values():
        row["involvedObject"].update(uid=UID, fieldPath="spec.containers{api}")
    event = events["Killing" if change.startswith("kill_") else "Unhealthy"]
    obj = event["involvedObject"]
    change = change.removeprefix("kill_")
    if change == "stale":
        obj["uid"] = "old-" + UID
    elif change == "event_missing":
        del obj["uid"]
    elif change == "pod_missing":
        del meta["uid"]
    elif change == "empty":
        obj["uid"] = ""
    elif change == "invalid":
        meta["uid"] = obj["uid"] = " "
    elif change == "sidecar":
        obj["fieldPath"] = "spec.containers{sidecar}"
    elif change == "no_container":
        del obj["fieldPath"]
    elif change == "early":
        event["lastTimestamp"] = EARLY
    elif change == "bad_time":
        event["lastTimestamp"] = "unknown"
    elif change == "bad_creation":
        meta["creationTimestamp"] = None
    elif change == "offset":
        event["lastTimestamp"] = "2026-11-20T18:00:00+08:00"
    elif change == "earlier_process":
        pod["status"]["containerStatuses"][0]["state"]["running"]["startedAt"] = (
            "2026-11-20T10:05:00.000000001Z"
        )
    elif change == "not_controller":
        meta["ownerReferences"][0]["controller"] = False
    elif change == "two_owners":
        meta["ownerReferences"].append({"kind": "ReplicaSet", "name": "other"})
    elif change == "deleting":
        meta["deletionTimestamp"] = "2026-11-20T10:05:10Z"
    elif change != "bound":
        raise ValueError(change)
    return cluster


def pair(case, cluster):
    decision, tools, prompt = run(cluster, proposal(case))
    checks = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    rule = RuleBaselineAgent().diagnose("check", NS, checks).diagnosis
    return decision, rule, prompt, tools, checks


def report():
    rows = {}
    for case, change, group in cases():
        code, rule, text, tools, checks = pair(case, make(case, change))
        row = rows.setdefault(group, Counter())
        row.update(
            cases=1,
            accepted_code=int(code.cause_category == "probe_misconfigured"),
            accepted_rule=int(rule.cause_category == "probe_misconfigured"),
            both_pending=int(code.status == rule.status == "undetermined"),
            visible_proof=int("探针核对" in text),
            leaks=int(UID in repr((text, code, rule, tools.trace.events, checks.trace.events))),
            code_calls=tools.budget.tool_calls,
            rule_calls=checks.budget.tool_calls,
            code_reads=len(tools.runner.calls),
            rule_reads=len(checks.runner.calls),
            scripted=tools.budget.model_calls,
        )
    return rows


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))

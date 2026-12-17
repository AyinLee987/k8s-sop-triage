"""Use invented markers to check whether config literals reach agent outputs."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, REDIS_CONF, FakeCluster

from triage.agents import CodeSopAgent, RuleBaselineAgent, TextSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

TARGETS = {"password": "worker", "api_password_notready": "api", "redis_requirepass": "redis"}
CHANNELS = ("tool", "cached", "rule", "code_input", "text_input")


def _tools(state, marker):
    cluster = FakeCluster(state)
    name = TARGETS[state]
    if name == "redis":
        cluster.configmaps["redis-config"]["redis.conf"] = REDIS_CONF + "requirepass " + marker + "\n"
    else:
        env = cluster.deploys[name]["spec"]["template"]["spec"]["containers"][0]["env"]
        (entry,) = [e for e in env if e.get("name") == "REDIS_PASSWORD"]
        entry["value"] = marker
    return ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())


def trial(state, marker):
    name = TARGETS[state]
    if name == "redis":
        tool, args = "get_configmap", {"name": "redis-config"}
    else:
        tool, args = "get_workload", {"kind": "deployment", "name": name}
    direct = _tools(state, marker)
    first = direct.dispatch(tool, args)
    cached = direct.dispatch(tool, args)
    rule = _tools(state, marker)
    answer = RuleBaselineAgent().diagnose("check", NS, rule).diagnosis
    code = _tools(state, marker)
    fixed = FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')])
    CodeSopAgent(fixed).diagnose("check", NS, code)
    text = _tools(state, marker)
    script = FakeLLM(
        [
            ChatResult("", [{"id": "one", "name": tool, "arguments": args}]),
            ChatResult(
                "", [{"id": "two", "name": "submit_diagnosis", "arguments": {"status": "undetermined"}}]
            ),
        ]
    )
    TextSopAgent(script).diagnose("check", NS, text)
    if len(script.seen) != 2 or len(fixed.seen) != 1:
        raise ValueError("unexpected response count")
    expected = "dependency_config_error" if name == "redis" else "dependency_auth_failed"
    matched = (
        answer.status == "root_cause_found"
        and answer.cause_category == expected
        and answer.object
        == {"kind": "StatefulSet" if name == "redis" else "Deployment", "name": name, "namespace": NS}
    )
    views = {
        "tool": first,
        "cached": cached,
        "rule": answer.to_dict(),
        "code_input": fixed.seen,
        "text_input": script.seen,
    }
    counters = Counter(cases=1, matched=int(matched))
    for session in (direct, rule, code, text):
        counters.update(
            calls=session.budget.tool_calls,
            reads=len(session.runner.calls),
            scripted_turns=session.budget.model_calls,
        )
    return views, counters


def report():
    counts = Counter()
    exposed = Counter()
    stable = Counter()
    for state in TARGETS:
        compared = []
        for marker in ("synthetic-marker-A", "synthetic-marker-B-with-more-characters"):
            views, counters = trial(state, marker)
            counts.update(counters)
            for label in CHANNELS:
                exposed[label] += marker in json.dumps(views[label], ensure_ascii=False)
            compared.append(views)
        left, right = compared
        for label in CHANNELS:
            stable[label] += left[label] == right[label]
    return {"totals": counts, "visible_markers": exposed, "identical_pairs": stable}


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))

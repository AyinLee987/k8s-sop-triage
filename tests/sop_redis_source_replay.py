"""Compare credential declaration categories in a fixed single inventory and in SOP inputs."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster
from sop_redis_event_replay import tools_for

from triage.agents import CodeSopAgent
from triage.llm import ChatResult, FakeLLM

FIELD = "redis_password_difference"
LABEL = "认证失败 Pod 的密码声明差异"
VIEWS = ("branch", "api", "worker")
MODES = ("direct", "name", "key", "optional", "duplicate", "none", "sibling", "original")
MARKER = "fake-name"


def setup(view, mode, marker=MARKER):
    cluster = FakeCluster("secret_rotated" if view == "branch" else "healthy")
    pod = {"branch": "api-9b2c-c", "api": "api-6c9f-a", "worker": "worker-7d4b-a"}[view]
    event = "redis_retry" if view == "worker" else "redis_unavailable"
    cluster.logs[pod] = [json.dumps({"event": event, "error_type": "AuthenticationError"})]
    selected = "api-6c9f-b" if mode == "sibling" else pod
    env = cluster.pods[selected]["spec"]["containers"][0]["env"]
    assert env[0]["name"] == "REDIS_PASSWORD"
    if mode in ("direct", "sibling"):
        env[0] = {"name": "REDIS_PASSWORD", "value": marker}
    elif mode in ("name", "key", "optional"):
        env[0]["valueFrom"]["secretKeyRef"][mode] = True if mode == "optional" else marker
    elif mode == "duplicate":
        env.append({"name": "REDIS_PASSWORD", "value": marker})
    elif mode == "none":
        del env[0]
    elif mode != "original":
        raise ValueError("unsupported declaration")
    return cluster, pod


def inputs(view, mode, marker=MARKER):
    cluster, name = setup(view, mode, marker)
    model = FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')])
    tools = tools_for(cluster)
    CodeSopAgent(model).diagnose("check", NS, tools)
    direct = tools_for(cluster)
    facts = direct.overview()
    cached = direct.overview()
    text = model.seen[0][-1]["content"]
    if marker in repr((facts, cached, text, tools._cache, direct._cache)):
        raise ValueError("private fragment")
    changed = {p["name"] for p in facts["pods"] if FIELD in p}
    return (
        text,
        facts,
        {
            "cases": 1,
            "delta": int(name in changed),
            "another": len(changed - {name}),
            "notice": int(LABEL in text),
            "denies_override": int("没有覆盖" in text),
            "reads": len(tools.runner.calls),
            "calls": tools.budget.tool_calls,
            "replies": tools.budget.model_calls,
        },
    )


def collect():
    result = {}
    for group, modes in (("confirmed", MODES[:3]), ("uncertain", MODES[3:6]), ("unrelated", MODES[6:])):
        stats = Counter()
        for view in VIEWS:
            original, _, _ = inputs(view, "original")
            for mode in modes:
                text, facts, row = inputs(view, mode)
                other, second, again = inputs(view, mode, "unrelated-token")
                if (text, facts, row) != (other, second, again):
                    raise ValueError("marker dependence")
                stats.update(row)
                stats["different_prompt"] += int(text != original)
        result[group] = stats
    return result


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))

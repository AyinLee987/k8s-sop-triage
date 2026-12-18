"""Exercise named review policies through the ordinary matrix diagnosis function."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_api_selector_replay import handle_for
from sop_api_submit_replay import packet
from sop_redis_clear_replay import WRONG, script
from sop_redis_peer_replay import OLD, SECOND, fixture
from sop_redis_received_replay import request
from sop_startup_recovery_replay import reply_text, scene

from triage.agents import ARMS
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.runner import diagnose_once, versions

ARMS_FOR = {
    "selector": ("code", "code-api-service"),
    "route_unknown": ("code", "code-api-service"),
    "direct_pod": ("code", "code-api-service"),
    "missing_owner": ("code", "code-api-service"),
    "startup": ("code", "code-startup"),
    "startup_gap": ("code", "code-startup"),
    "both_seen": ("code", "code-redis-review", "code-redis-read"),
    "one_hidden": ("code", "code-redis-review", "code-redis-read"),
}
SINCE = "2026-11-20T10:01:00Z"


def example(case):
    if case in ("both_seen", "one_hidden"):
        cluster = fixture("same", True)
        replies = script("submit", WRONG)
        observed = [SECOND, OLD] if case == "both_seen" else [SECOND]
        replies.insert(1, ChatResult("", [request(name, i) for i, name in enumerate(observed)]))
        return cluster.handle, "API authentication errors", replies
    if case in ("startup", "startup_gap"):
        cluster = scene("command_path" if case == "startup" else "conflict")
        return cluster.handle, "worker startup fails", [ChatResult(reply_text("clear"))]
    symptoms = {
        "selector": "通过 Service/api 的请求超时。",
        "route_unknown": "API 请求失败",
        "direct_pod": "直连 API Pod 失败，Service/api 正常",
        "missing_owner": "Service/api 请求失败",
    }
    return (
        handle_for("unbound_slice" if case == "missing_owner" else "original"),
        symptoms[case],
        packet("form"),
    )


def run(case, arm):
    handle, symptom, replies = example(case)
    runner, model = FakeRunner(handle), FakeLLM(replies)
    record = diagnose_once(arm, model, runner, NS, symptom, SINCE, 0, 0, budget_factory=Budget)
    assert not model.script and record["stop_reason"] == "submitted"
    assert record["agent"]["arm"] == arm and record["cost_usd"] == 0
    return record, model.seen, sorted(runner.calls)


def collect():
    result = {}
    for case, variants in ARMS_FOR.items():
        output = {}
        for arm in variants:
            if arm not in ARMS:
                continue
            row, seen, reads = run(case, arm)
            if arm == "code":
                prompt = seen
            else:
                assert seen == prompt
            d = row["diagnosis"]
            output[arm] = [
                d["status"],
                d["cause_category"],
                (d.get("object") or {}).get("name"),
                row["budget"]["model_calls"],
                row["budget"]["tool_calls"],
                len(reads),
            ]
        result[case] = output
    files = versions()
    return {
        "runs": result,
        "registered": sorted(ARMS),
        "tracked": [
            name
            for name in (
                "triage/agents/__init__.py",
                "triage/agents/redis_auth_review.py",
                "triage/agents/redis_peer.py",
                "triage/agents/service_route.py",
                "triage/agents/startup_recovery.py",
                "triage/endpoint_readiness.py",
                "triage/redis_source.py",
            )
            if name in files
        ],
    }


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))

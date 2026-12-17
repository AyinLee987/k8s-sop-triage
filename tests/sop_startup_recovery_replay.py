"""Replay identical model replies and cluster observations with optional worker recovery."""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_startup_pod_replay import HELD, POD, TARGET, citations, proposal, setup

from triage.agents import CodeSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

POSITIVES = ("command_path", "short_path", "system_path")
NEGATIVES = (
    "more_lines",
    "conflict",
    "empty",
    "unreadable",
    "omitted",
    "truncated",
    "two_workers",
    "api_also_down",
    "updating",
    "extra_event",
    "other_module",
    "no_exit",
    "other_reason",
    "availability_conflict",
)
REFUSED = (
    "object",
    "namespace",
    "bad_quote",
    "extra_quote",
    "uncertain",
    "mismatch",
    "no_namespace",
    "ambiguous",
    "notes",
    "malformed",
    "false_target",
    "false_proof",
)
REPAIRS = {
    "none": "missing_citation",
    "first": "missing_citation",
    "second": "missing_citation",
    "clear": "false_clear",
}


def controls():
    for source in POSITIVES:
        for reply, kind in REPAIRS.items():
            yield kind, source, reply
        yield "already_correct", source, "correct"
        for reply in REFUSED:
            yield "conflicting_reply", source, reply
    for source in (*HELD, *NEGATIVES):
        for reply in ("none", "clear"):
            yield "insufficient_scene", source, reply


def scene(source):
    cluster = setup("command", source if source in HELD else "match")
    previous = cluster.prev_logs[POD]
    status = cluster.pods[POD]["status"]["containerStatuses"][0]
    if source in ("short_path", "system_path"):
        path = "python" if source == "short_path" else "/usr/bin/python"
        previous[0] = previous[0].replace("/usr/local/bin/python", path)
    elif source == "more_lines":
        previous.append("another line")
    elif source == "conflict":
        previous.append("worker started")
    elif source == "empty":
        previous.clear()
    elif source == "unreadable":
        del cluster.prev_logs[POD]
    elif source == "omitted":
        previous.insert(0, "worker started " + "x" * 7000)
    elif source == "truncated":
        previous.append("x" * 7000)
    elif source == "two_workers":
        peer = POD + "-peer"
        cluster.pods[peer] = deepcopy(cluster.pods[POD])
        cluster.pods[peer]["metadata"]["name"] = peer
    elif source == "api_also_down":
        cluster.deploys["api"]["status"]["readyReplicas"] = 1
    elif source == "updating":
        cluster.deploys["worker"]["status"]["updatedReplicas"] = 0
    elif source == "extra_event":
        cluster._ev(POD, "FailedMount", "mount failed")
    elif source == "other_module":
        previous[0] = previous[0].replace("app.workers", "app.worker_helpers")
    elif source == "no_exit":
        status["lastState"]["terminated"].pop("exitCode")
    elif source == "other_reason":
        status["lastState"]["terminated"]["reason"] = "Completed"
    elif source == "availability_conflict":
        cluster.deploys["worker"]["status"]["availableReplicas"] = 1
    elif source not in (*HELD, *POSITIVES):
        raise ValueError("unexpected cluster variation")
    return cluster


def reply_text(reply):
    data = proposal("command")
    proof = data["evidence"]
    if reply == "clear" or reply.startswith("false_"):
        data = {"status": "no_fault_found", "cause_category": "no_fault"}
        if reply == "false_target":
            data["object"] = {"name": "api"}
        if reply == "false_proof":
            data["evidence"] = ["another check"]
    elif reply == "correct":
        pass
    elif reply == "first":
        data["evidence"] = proof[:1]
    elif reply == "second":
        data["evidence"] = proof[1:]
    else:
        data["evidence"] = []
        if reply == "object":
            data["object"]["name"] = "api"
        elif reply == "namespace":
            data["object"]["namespace"] = "other"
        elif reply == "no_namespace":
            data["object"].pop("namespace")
        elif reply == "bad_quote":
            data["evidence"] = [proof[1].replace(POD, "worker-other")]
        elif reply == "extra_quote":
            data["evidence"] = [proof[0], "another source"]
        elif reply == "uncertain":
            data["unknowns"] = ["cannot check"]
        elif reply == "mismatch":
            data["cause"] = "different module"
        elif reply == "ambiguous":
            return '{"evidence":["contradictory"],' + json.dumps(data)[1:]
        elif reply == "malformed":
            return "another claim " + json.dumps(data)
        elif reply == "notes":
            data["comment"] = "other evidence"
        elif reply != "none":
            raise ValueError("unexpected judgment")
    return json.dumps(data)


def run(source, reply, enabled):
    cluster = scene(source)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    fixed = FakeLLM([ChatResult(reply_text(reply))])
    actor = CodeSopAgent(fixed, recover_startup=True) if enabled else CodeSopAgent(fixed)
    result = actor.diagnose("check", NS, tools)
    if result.stop_reason != "submitted" or tools.budget.model_calls != 1 or len(fixed.seen) != 1:
        raise ValueError("unexpected fallback or additional judgment")
    return result, tools, fixed.seen


def verified(answer):
    return (
        answer.status == "root_cause_found"
        and answer.cause_category == "wrong_command"
        and answer.object == TARGET
        and answer.evidence == citations("command")
    )


def report():
    outcomes = defaultdict(Counter)
    for label, source, reply in controls():
        before, first, prompt = run(source, reply, False)
        after, second, replay = run(source, reply, True)
        a, b = before.diagnosis, after.diagnosis
        group = outcomes[label]
        group.update(
            pairs=1,
            same_prompts=int(prompt == replay),
            same_queries=int(sorted(first.runner.calls) == sorted(second.runner.calls)),
            changed=int(a != b),
            marked=int(bool(after.notes)),
            before_verified=int(verified(a)),
            after_verified=int(verified(b)),
            before_held=int(a.status == "undetermined"),
            after_held=int(b.status == "undetermined"),
        )
        for key, actor in (("before", first), ("after", second)):
            group.update(
                {
                    key + "_calls": actor.budget.tool_calls,
                    key + "_reads": len(actor.runner.calls),
                    key + "_scripted": actor.budget.model_calls,
                }
            )
    return dict(outcomes)


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))

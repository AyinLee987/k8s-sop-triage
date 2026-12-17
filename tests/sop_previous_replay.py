"""Control prior-container lookup separately from the current worker failure."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_startup_pod_replay import POD, proposal, setup

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner, KubeResult
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

DETAIL = f'previous terminated container "worker" in pod "{POD}" not found'
ERROR = "Error from server (BadRequest): " + DETAIL
SUPPORTED = ("exact", "newline", "crlf")
HELD = (
    "timeout",
    "denied",
    "connection",
    "other_pod",
    "other_container",
    "wrong_code",
    "partial",
    "suffix",
    "prefix",
    "two_lines",
    "stdout",
    "no_output",
    "empty_success",
    "blank_success",
    "actual_logs",
    "too_large",
    "missing_last",
    "nonempty_last",
    "last_running",
    "different_reason",
    "duplicate",
    "raw",
)


def previous(case):
    if case == "timeout":
        return KubeResult(False, "", ERROR, 1, timed_out=True)
    if case == "wrong_code":
        return KubeResult(False, "", ERROR, 127)
    if case == "stdout":
        return KubeResult(False, "partial result", ERROR, 1)
    if case in ("empty_success", "blank_success", "actual_logs", "too_large"):
        return KubeResult(
            True,
            {
                "empty_success": "",
                "blank_success": "\n",
                "actual_logs": "worker started",
                "too_large": "x" * 7200,
            }[case],
        )
    message = {
        "denied": "Error from server (Forbidden): cannot get logs",
        "connection": "dial tcp: connection refused",
        "other_pod": ERROR.replace(POD, POD + "-peer"),
        "other_container": ERROR.replace('"worker"', '"other"'),
        "partial": ERROR[:-3],
        "suffix": ERROR + " " * 400 + "unrelated",
        "prefix": "issue: " + ERROR,
        "two_lines": ERROR + "\nunrelated",
        "duplicate": ERROR + "\n" + ERROR,
        "newline": ERROR + "\n",
        "crlf": ERROR + "\r\n",
        "no_output": "",
        "different_reason": ERROR.replace("BadRequest", "NotFound"),
        "raw": DETAIL,
    }.get(case, ERROR)
    return KubeResult(False, "", message, 1)


def session(case):
    if case not in (*SUPPORTED, *HELD):
        raise ValueError("unknown lookup condition")
    cluster = setup("start_error", "match")
    status = cluster.pods[POD]["status"]["containerStatuses"][0]
    if case == "missing_last":
        status.pop("lastState")
    elif case == "nonempty_last":
        status["lastState"] = {"terminated": {"exitCode": 0}}
    elif case == "last_running":
        status["lastState"] = {"running": {"startedAt": "2026-11-20T10:00:00Z"}}

    def handle(args):
        if "logs" in args:
            if POD not in args or "--previous" not in args:
                raise ValueError("wrong lookup")
            return previous(case)
        return cluster.handle(args)

    return ReadOnlyTools(FakeRunner(handle), NS, Budget())


def run(case, model):
    tools = session(case)
    fake = FakeLLM([ChatResult(json.dumps(proposal("start_error")))])
    actor = CodeSopAgent(fake) if model else RuleBaselineAgent()
    result = actor.diagnose("check", NS, tools)
    if result.notes or tools.budget.model_calls != int(model):
        raise ValueError("unexpected fallback")
    return result.diagnosis, tools, fake.seen


def report():
    output = {}
    for model in (False, True):
        for label, cases in (("supported", SUPPORTED), ("held", HELD)):
            totals = Counter()
            for case in cases:
                ans, tools, _ = run(case, model)
                totals.update(
                    cases=1,
                    calls=tools.budget.tool_calls,
                    reads=len(tools.runner.calls),
                    scripted=tools.budget.model_calls,
                    attributed=int(ans.status == "root_cause_found" and ans.cause_category == "wrong_command"),
                    held=int(ans.status == "undetermined"),
                )
            output[label + ("_code" if model else "_rule")] = totals
    return output


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))

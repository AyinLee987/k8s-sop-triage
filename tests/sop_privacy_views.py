"""Synthetic credential exposure checks shared by the Pod and workload trials."""

from collections import Counter

from fake_cluster import NS

from triage.agents import CodeSopAgent, RuleBaselineAgent, TextSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools


def inspect(cluster, name, args):
    def session():
        return ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())

    direct = session()
    first = direct.dispatch(name, args)
    cached = direct.dispatch(name, args)
    rule = session()
    answer = RuleBaselineAgent().diagnose("check", NS, rule).diagnosis
    code = session()
    fixed = FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')])
    CodeSopAgent(fixed).diagnose("check", NS, code)
    text = session()
    script = FakeLLM(
        [
            ChatResult("", [{"id": "one", "name": name, "arguments": args}]),
            ChatResult(
                "", [{"id": "two", "name": "submit_diagnosis", "arguments": {"status": "undetermined"}}]
            ),
        ]
    )
    TextSopAgent(script).diagnose("check", NS, text)
    if len(script.seen) != 2 or len(fixed.seen) != 1:
        raise ValueError("unexpected model turns")
    views = {
        "tool": first,
        "cached": cached,
        "rule": answer.to_dict(),
        "code_input": fixed.seen,
        "text_input": script.seen,
    }
    counts = Counter(cases=1)
    for actor in (direct, rule, code, text):
        counts.update(
            calls=actor.budget.tool_calls,
            reads=len(actor.runner.calls),
            scripted_turns=actor.budget.model_calls,
        )
    return views, counts

"""A mismatched declaration is a review target, not proof of which password is wrong."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_redis_clear_replay import EXITS, WRONG, script
from sop_redis_event_replay import tools_for
from sop_redis_source_replay import MARKER, VIEWS, setup

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.llm import FakeLLM

CHANGED = ("direct", "key", "name")
CONTROLS = ("original", "none", "sibling", "duplicate", "optional")


def measure(view, mode):
    cluster, pod = setup(view, mode)
    tools = tools_for(cluster)
    rule = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    counts = Counter(
        rule_runs=1,
        rule_tools=tools.budget.tool_calls,
        rule_held=int(rule.status == "undetermined"),
        rule_secret=int((rule.object or {}).get("kind") == "Secret"),
        rule_target=int("Pod/" + pod + " 报 Redis" in repr(rule.evidence)),
    )
    for route in EXITS:
        runs = []
        for on in (False, True):
            model = FakeLLM(script(route, WRONG))
            tools = tools_for(cluster)
            result = CodeSopAgent(model, review_redis_auth=on).diagnose("check", NS, tools)
            if MARKER in repr((model.seen, result, rule)):
                raise ValueError("unexpected private fragment")
            runs.append(
                (
                    result,
                    model.seen,
                    sorted(tools.runner.calls),
                    tools.budget.tool_calls,
                    tools.budget.model_calls,
                )
            )
        a, b = runs
        if a[1:] != b[1:] or a[0].stop_reason != b[0].stop_reason:
            raise ValueError("unmatched inputs or cost")
        d = b[0].diagnosis
        counts.update(
            pairs=1,
            changed=int(a[0].diagnosis != d),
            tools=b[3],
            replies=b[4],
            held=int(d.status == "undetermined"),
            secret=int((d.object or {}).get("kind") == "Secret"),
            target=int("Pod/" + pod + " 报 Redis" in repr(d.evidence)),
        )
    return counts


def collect():
    out = {}
    for label, modes in (("drift", CHANGED), ("controls", CONTROLS)):
        counts = Counter()
        for view in VIEWS:
            for mode in modes:
                counts.update(measure(view, mode))
        out[label] = counts
    return out


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))

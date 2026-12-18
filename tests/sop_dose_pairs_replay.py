"""Can a stopped budget or a missing baseline masquerade as a dose regression?"""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))

from triage.experiments import overfit


def row(dose, good, **options):
    return {
        "experiment": "overfit",
        "study": "simulated-study",
        "arm": "code",
        "backend": "fake",
        "scenario": "example",
        "split": "dev",
        "rep": 1,
        "seed": 7,
        "dose": dose,
        "note_ids": [str(i) for i in range(dose)],
        "agent": {"arm": "code", "llm": {"model": "simulator"}, "sop_extra_chars": 17 * dose},
        "versions": {"sim": "one"},
        "grade": {"correct": good},
        "diagnosis": {"status": "root_cause_found", "cause_category": "other"},
        "usage": {"prompt_tokens": 27, "completion_tokens": 1},
        "cost_usd": 0.00042,
        **options,
    }


def cases():
    zero = row(0, True)
    bad = row(10, False)
    return {
        "nonzero": [row(5, True), bad],
        "seed": [zero, dict(bad, seed=8)],
        "study": [zero, dict(bad, study="another")],
        "backend": [zero, dict(bad, backend="real")],
        "split": [zero, dict(bad, split="holdout")],
        "versions": [zero, dict(bad, versions={"sim": "two"})],
        "model": [zero, dict(bad, agent={"arm": "code", "llm": {"model": "other"}})],
        "switch": [zero, dict(bad, agent={**bad["agent"], "review_redis_auth": True})],
        "rep": [zero, dict(bad, rep=2)],
        "duplicate": [zero, zero, bad],
        "reset": [zero, dict(bad, reset_failure="unhealthy")],
        "limit": [zero, dict(bad, stop_reason="experiment_cost_limit")],
        "unknown": [zero, dict(bad, stop_reason="model_usage_unknown", cost_incomplete=True)],
        "incomplete": [zero, bad, row(10, True, rep=2)],
        "bad_baseline": [row(0, False), bad],
        "sibling": [zero, row(0, False, rep=2), bad, row(10, True, rep=2)],
        "positive": [zero, bad],
        "real_budget": [zero, dict(bad, stop_reason="max_tool_calls")],
        "repetition": [zero, row(0, True, rep=2), row(10, True), dict(bad, rep=2)],
        "same": [zero, row(10, True)],
    }


def collect():
    result = {}
    for name, rows in cases().items():
        saved = deepcopy(rows)
        text = overfit.render_dose_report(rows)
        assert saved == rows
        result[name] = {
            "regression": any(line.startswith("- code") and " / example" in line for line in text.splitlines()),
            "one_of_two": "1/2 次出错" in text,
            "zero_of_one": "0%（0/1）" in text,
            "all_clear": "没有发现回退" in text,
        }
    return result


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))

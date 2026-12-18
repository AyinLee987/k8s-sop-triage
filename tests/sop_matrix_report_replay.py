"""Synthetic matrices with known coverage, costs and original grades."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from triage.report import render


def row(correct=True, **kwargs):
    return {
        "scenario": "alpha",
        "split": "dev",
        "mechanism": "auth",
        "arm": "code",
        "agent": {"arm": "code", "llm": {"model": "mock-a"}},
        "rep": 1,
        "grade": {"correct": correct},
        "diagnosis": {"status": "undetermined", "cause_category": "other", "cause": "sample"},
        "budget": {
            "wall_seconds": 3,
            "model_calls": 1,
            "model_retry_calls": 0,
            "tool_calls": 4,
            "duplicate_calls": 1,
        },
        "usage": {"prompt_tokens": 30, "completion_tokens": 5},
        "cost_usd": 0.0003,
        **kwargs,
    }


def cases():
    ok = row()
    bad = row(False, rep=2)
    alt = row(arm="rule", agent={"arm": "rule"}, scenario="beta")
    return {
        "missing_arm": [ok, alt],
        "mixed_env": [ok, dict(bad, scenario="beta", env_failure="no setup")],
        "env_only": [dict(bad, env_failure="no setup")],
        "no_grade": [ok, dict(bad, grade=None)],
        "non_bool": [dict(bad, grade={"correct": "false"})],
        "reset": [ok, dict(bad, reset_failure="failed")],
        "price": [ok, dict(bad, stop_reason="experiment_cost_limit")],
        "response": [ok, dict(bad, stop_reason="model_invalid_response")],
        "usage": [ok, dict(bad, stop_reason="model_usage_unknown")],
        "split": [ok, dict(bad, split="holdout")],
        "mechanism": [ok, dict(bad, mechanism="config")],
        "policy": [ok, dict(bad, agent={**bad["agent"], "review_redis_auth": True})],
        "model": [ok, dict(bad, agent={"arm": "code", "llm": {"model": "mock-b"}})],
        "dose": [dict(ok, dose=0), dict(bad, dose=1)],
        "version": [dict(ok, versions={"sim": "v1"}), dict(bad, versions={"sim": "v2"})],
        "study": [dict(ok, study="study-A"), dict(bad, study="study-B")],
        "pending": [dict(ok, grade={"correct": True, "needs_review": True})],
        "control_reps": [ok, bad],
        "control_limit": [ok, dict(bad, stop_reason="max_tool_calls")],
        "control_error": [bad],
        "control_env": [ok, dict(bad, env_failure="failed")],
        "control_all": [ok, dict(ok, rep=2)],
    }


def collect():
    results = {}
    for k, rows in cases().items():
        original = deepcopy(rows)
        text = render(rows)
        assert original == rows
        results[k] = {
            "rates": [r for r in text.splitlines() if r.startswith(("| auth |", "| config |"))],
            "details": text.count("status=undetermined"),
            "cost": f"已知费用合计 USD {sum(r['cost_usd'] for r in rows):.5f}" in text,
        }
    return results


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))

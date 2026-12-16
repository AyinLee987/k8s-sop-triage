"""Frozen independent reads plus a direct rule control. No external calls."""

import json
from collections import Counter, defaultdict
from hashlib import sha256

import pytest

from scripts import tool_context_trial as trial
from triage import tool_retry_context as retry

_OBSERVED = {
    "current": (
        "ae1d9a8bd80c79d6f41fe23a8d75e42b9d43881d661a9b2b19dcb67890a64860",
        ["U", "U", "U", "U", "U", "U", "U", "U", "U", "U", "U", "U", "U", "U", "U", "U", "U", "U", "U"],
    ),
    "context": (
        "ab0637aa5e34c8182cbcf17cced613626de127cf7814bcdc07267ec6f44fc7aa",
        ["B", "D", "N", "I", "B", "W", "W", "D", "N", "F", "V", "W", "E", "I", "W", "E", "N", "V", "N"],
    ),
    "history": (
        "e86f11d27b742079b12ed601efba62d8f46aed29a198a08ff9aef2a164e1dae7",
        ["D", "F", "N", "I", "W", "V", "N", "W", "B", "E", "D", "E", "B", "I", "W", "W", "N", "N", "V"],
    ),
}


@pytest.mark.parametrize("arm", trial._ARMS)
def test_exact_frozen_replay_and_complete_coverage(arm):
    digest, choices = _OBSERVED[arm]
    prompt = trial.prompt(arm)
    assert sha256(prompt.encode()).hexdigest() == digest
    assert len(set(trial._order(arm))) == len(trial._cases()) == 19
    assert len(prompt.splitlines()) == 21
    assert trial.score(arm, choices) == {
        "exact": 0 if arm == "current" else 19,
        "wrong": 0,
        "withheld": 19 if arm == "current" else 0,
        "new_when_prior": 0,
    }
    assert '"route"' not in prompt
    if arm != "history":
        assert all(
            marker not in prompt for marker in ("boutique", "spec.ports", "jq_expr", "addresses[]", "demo")
        )


def test_present_request_alone_has_only_two_distinct_observations():
    groups = defaultdict(Counter)
    for kind, condition in trial._cases():
        key = json.dumps(trial._view("current", kind, condition), sort_keys=True)
        groups[key][trial._TRUTH[condition]] += 1
    assert len(groups) == 2 and sum(max(g.values()) for g in groups.values()) == 4
    assert trial.score("history", ["N"] * 19) == {"exact": 4, "wrong": 15, "withheld": 0, "new_when_prior": 12}


def test_same_task_is_already_decidable_by_local_rules():
    # Translate local decisions once, independently of condition labels.
    branches = {"wait": "W", "compare_requests": "B", "check_filter": "F", "review_preview": "N"}
    receipt = {"empty": "E", "nonempty": "I", "diagnostic": "D", "unverified": "V"}
    for kind, condition in trial._cases():
        history, _ = trial._input(kind, condition)
        (decision,) = retry.plan(history)["issues"]
        route = decision["route"]
        if route == "inspect_reply":
            (key,) = decision["prior"]
            step = receipt[key]
        else:
            step = branches[route]
        assert step == trial._TRUTH[condition]


def test_current_error_unchanged_when_old_reply_is_missing_corrupt_or_already_useful():
    for kind in ("table", "jq"):
        values = []
        for state in ("zero", "failed", "success", "invalid", "waiting", "mixed"):
            messages, shown = trial._input(kind, state)
            values.append(shown[-1])
            assert sum(m["role"] == "tool" for m in messages) == sum("reply" in record for record in shown)
            assert trial._view("context", kind, state).get("route") is None
        assert len({json.dumps(v) for v in values}) == 1


@pytest.mark.parametrize("invalid", ["WU", None, True, "", 1, "n", "a", "W "])
def test_no_partial_or_ambiguous_credit(invalid):
    with pytest.raises(ValueError):
        trial.score("current", [invalid] + ["U"] * 18)
    with pytest.raises(ValueError):
        trial.score("current", ["U"] * 18)
    with pytest.raises(ValueError):
        trial.score("unknown", ["U"] * 19)

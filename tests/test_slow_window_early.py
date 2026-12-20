"""The four controls are byte-identical to the archived pre-review task."""

from copy import deepcopy

import pytest

from scripts import slow_window_early as early
from triage import drift_prompt, tool_evidence


def test_arms_and_digests_are_locked_before_first_handoffs():
    plan = early.assignment()
    assert plan == {"A": 1, "B": 1, "C": 2, "D": 2}
    assert len(set(early.FROZEN.values())) == 8
    for key, n in plan.items():
        assert early.FROZEN[key + str(3 - n)] == early.lab.FROZEN[key]
        assert early.FROZEN[key + str(n)] != early.lab.FROZEN[key]


def test_only_the_original_bound_message_may_gain_an_explanation(monkeypatch):
    args = "{}"
    prefix = tool_evidence._ECHO + args + tool_evidence._END + tool_evidence._META + "{}\n"
    calls = [{"id": i, "function": {"arguments": args}} for i in ("one", "two")]
    h = [{"tool_calls": calls}] + [
        {"tool_call_id": i, "content": prefix + "original"} for i in ("one", "two")
    ]
    original = early._render(h)
    monkeypatch.setitem(early.lab.FROZEN, "A", early.lab.hashes({"A": original})["A"])
    edited = deepcopy(h)
    suffix = "\n\n" + drift_prompt._COUNT_GUIDE + early.lab.log_budget_review._HINT
    edited[-1]["content"] += suffix

    def prepare(*_, **kw):
        if kw.get("log_count_guide"):
            return {"messages": edited, "through_turn": 1}
        return None

    monkeypatch.setattr(drift_prompt, "_prepare", prepare)
    assert early.pair(h, "A") == (original, original[:-1] + suffix + "\n")
    edited[1]["content"] += suffix
    with pytest.raises(ValueError):
        early.pair(h, "A")

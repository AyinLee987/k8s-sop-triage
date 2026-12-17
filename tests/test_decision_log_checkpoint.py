"""Controls for isolation, timeliness and unobserved changes in the paired log trial."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from scripts import decision_log_repeat as lab


def _notice(position):
    return {
        "source": position,
        "pending": [],
        "last": [{"issued": 3, "turn": 2, "state": "repeat_text"}],
        "advice": ["第 2 轮请求 #3 缺少可核实的新日志页。"],
    }


@pytest.mark.parametrize(
    "fault",
    [None, "read", "early", "late", "source", "request", "reply", "hidden", "advice", "omit", "observation"],
)
def test_fixed_checkpoint_detects_intervention_or_leakage(monkeypatch, fault):
    def arm(_ctx, early, late, omit, adopt, *, position, reverse, before_completion=None):
        blocked = adopt and not omit
        count = 2 + int(adopt and omit)
        request = {"position": position, "scheduled": omit}
        visible = {"result": "repeat" if blocked else late, "early": early}
        if before_completion is not None:
            note = _notice(position) if blocked else None
            notes = [None, None, note]
            if adopt:
                if fault == "early":
                    notes[1] = notes[2]
                if fault == "late":
                    notes.append(None)
                if fault == "source" and blocked:
                    note["source"] = 3
                if fault == "request":
                    request["position"] += 1
                if fault == "reply":
                    visible["early"] = int(early)
                if fault == "read":
                    count += 1
                if fault == "advice" and blocked:
                    note["advice"][0] += str(late)
                if fault == "omit" and omit:
                    notes[2] = _notice(position)
            elif fault == "observation":
                notes[2] = _notice(position)
            before_completion.notes = notes
        if blocked and fault == "hidden":
            visible["secret"] = late
        return {"row": (request, visible, {"timing": reverse})}, blocked, count

    monkeypatch.setattr(lab, "_arm", arm)
    if fault:
        with pytest.raises(ValueError):
            lab._checkpoint(None)
        return
    result = lab._checkpoint(None)
    assert result["checked_streams"] == 64 and result["before_calls"] == 192
    assert result["pairs"] == result["no_edit_controls"] == 32
    assert result["paired_requests"] + result["control_requests"] == 288
    assert result["alerts"] == result["verified_later"] == 16
    assert result["changed_behind_refusal"] == result["hidden_pairs"] == 8
    assert result["baseline_reads"] == result["observed_reads"] == 80
    assert result["control_reads"] == 64


@pytest.mark.parametrize("fault", [None, "late", "repeated", "mutated", "early", "inactive"])
def test_checkpoint_cannot_see_reply_in_advance_or_modify_messages(fault):
    probe = lab._Before()
    history = [{"role": "assistant", "content": "unchanged"}]
    saved = deepcopy(history)
    probe.notes = [None]
    calls = []

    def check(messages, *, compacted):
        assert compacted is False
        calls.append(1)
        if fault == "mutated":
            messages[0]["content"] = "changed"
        if fault == "repeated":
            return _notice(1)
        return None

    guard = SimpleNamespace(
        observed=0 if fault == "early" else 1,
        active=fault != "inactive",
        latest={"state": "answer" if fault == "late" else "tools"},
        before_completion=check,
    )
    if fault:
        with pytest.raises(ValueError):
            probe(guard, history)
        return
    probe(guard, history)
    assert history == saved and probe.notes == [None, None] and len(calls) == 2


def test_mutually_exclusive_cli_modes():
    with pytest.raises(ValueError):
        lab.reproduce(None, None, None, parallel=True, checkpoint=True)

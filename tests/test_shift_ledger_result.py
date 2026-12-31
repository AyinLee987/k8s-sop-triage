"""R418 independent checks against the original streaming implementation."""

from copy import deepcopy

import pytest

from scripts import shift_ledger_result as r


def test_no_lookahead_vs_stateful_monitor():
    data = r.t.verified()["cases"]
    reasons = r.rubric(data)
    assert list(reasons.values()).count(["current", "past", "expired"]) == 4
    assert reasons["s05"] == ["current", "gap", "gap"]
    changed = deepcopy(data)
    changed["s01"]["series"][1][-1][1] = "gap"
    with pytest.raises(ValueError):
        r.rubric(changed)


def test_all_steps_replay_including_previous_answer():
    report = r.verified()
    assert report["score"]["total"]["n"] == report["cost"]["calls"] == 15
    assert report["score"]["stop"] == (report["score"]["total"]["correct"] == 15)
    broken = deepcopy(report["run"])
    marks = broken["parts"]["001"]["records"]["001"]["marks"]
    marks["claim"] = "unknown" if marks["claim"] != "unknown" else "closed"
    with pytest.raises(ValueError):
        r.calculate(broken)

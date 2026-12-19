"""Paired timings have no performance assertions. Synthetic histories and deterministic clocks."""

from copy import deepcopy

import pytest
from test_drift_first_verified import _example
from test_drift_verified_prompt import _boundaries, _input
from test_endpoint_query import ADDRESS, query
from test_tool_localization_query import _raw

from scripts import drift_prompt_timing as timing
from triage import drift_prompt
from triage.decision_drift_observer import _needs_verification


def test_no_second_parse_for_a_clear_draft_even_with_mutated_display(monkeypatch):
    h = _raw([query(ADDRESS)])["messages"]
    actor, rows, result = next(_boundaries(h))
    assert not result and not actor._may_have_feedback
    actor.current["events"].append({"kind": "fake", "turn": 1})
    calls = []
    monkeypatch.setattr(drift_prompt, "_prepare", lambda *a, **kw: calls.append(1))
    assert _input(actor, rows) is None and not calls


def test_possible_late_tie_never_depends_on_the_public_display():
    actor, rows, expected = next(_boundaries(_example()["messages"]))
    assert expected and actor._may_have_feedback
    actor.current.clear()
    assert _input(actor, rows) == expected


def test_only_the_known_empty_shape_shortcuts():
    step = {"turn": 1, "syntax": [], "events": [], "gaps": [{"kind": "check_fields"}]}
    assert not _needs_verification(step)
    for key in ("future_receipts", "address_checks", "port_checks", "events", "syntax"):
        assert _needs_verification({**step, key: [{}]})


@pytest.mark.parametrize("index", [0, 1])
def test_paired_timings_discard_warmup_and_alternate_order(monkeypatch, index):
    marks = []

    def measure(fn):
        return fn(), (len(marks), 0)

    monkeypatch.setattr(timing, "_measure", measure)
    result, times = timing._paired(lambda: marks.append("A"), lambda: marks.append("B"), index)
    assert result is None and len(times) == 4
    assert "".join(marks) == "AB" + ("BAAB" if index else "ABBA") * 2
    assert times[0][0][0] == 3 + index


@pytest.mark.parametrize("fail_at", [1, 2, 5])
def test_even_one_mismatch_invalidates_the_timing(fail_at):
    answers = iter([i == fail_at for i in range(1, 6)])
    with pytest.raises(ValueError):
        timing._paired(lambda: False, lambda: next(answers), 0)


def test_nearest_rank_and_sums_are_reported_for_each_round():
    costs = [[((0, 0), (0, (j + i) * 1_000_000)) for i in range(4)] for j in range(1, 21)]
    before = deepcopy(costs)
    assert timing._stats(costs, 1, 1) == {
        "total_ms": [210, 230, 250, 270],
        "median_total_ms": 240,
        "p95_ms": [19, 20, 21, 22],
    }
    assert costs == before

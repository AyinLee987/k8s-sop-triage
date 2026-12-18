"""Exercise evidence-budget decisions without importing the optional Holmes dependency."""

from __future__ import annotations

import json
from itertools import permutations

import pytest

from scripts import last_evidence_read as exp
from triage.evidence_retry import choose

A, B = frozenset({"input"}), frozenset({"output"})
BOTH, NONE = A | B, frozenset()


@pytest.mark.parametrize(
    "seen,offers,state,picked,contenders",
    [
        (NONE, {1: A, 2: B}, "insufficient", None, ()),
        (NONE, {4: BOTH, 1: B}, "unique", 4, (4,)),
        (A, {3: A, 4: B}, "unique", 4, (4,)),
        (A, {3: B, 1: BOTH}, "ambiguous", None, (1, 3)),
        (BOTH, {1: None}, "complete", None, ()),
        (B, {1: None, 2: A}, "unknown_scope", None, ()),
        (B, {}, "insufficient", None, ()),
    ],
)
def test_one_call_budget_cannot_pool_scopes_or_guess_unknown(seen, offers, state, picked, contenders):
    for order in permutations(offers.items()):
        outcome = choose(BOTH, seen, dict(order))
        assert (outcome.state, outcome.issued, outcome.candidates) == (state, picked, contenders)
        assert outcome.exploratory == (min(contenders) if contenders else None)
        assert outcome.state == state


@pytest.mark.parametrize(
    "seen,offers",
    [(A, {0: B}), (B, {True: A}), (B, {1: {"bad"}}), (frozenset({"x"}), {}), (A, {1: frozenset({"x"})})],
)
def test_no_ambiguous_numbering_or_mixed_goals(seen, offers):
    with pytest.raises(ValueError):
        choose(BOTH, seen, offers)


def _render(_, case):
    # Tiny literal-only test double; the real experiment uses the pinned upstream filter.
    params = {
        "namespace": "boutique",
        "pod_name": "frontend-synthetic",
        "start_time": None,
        "end_time": None,
        "limit": case.limit,
        "filter": case.include,
        "exclude_filter": case.exclude,
    }
    lines = [
        text for _, text in case.rows if case.include in text and not (case.exclude and case.exclude in text)
    ]
    body = "\n".join(json.dumps({"message": text, "occurrence": 1}) for text in lines)
    return params, "success" if lines else "no_data", body


def test_blind_selection_cannot_reveal_which_trace_is_hidden(monkeypatch):
    monkeypatch.setattr(exp.stages, "render", _render)
    monkeypatch.setattr(exp, "split_output", lambda page: (page, "metadata"))
    result = exp.study(None)
    assert result["total"]["cases"] == 22
    assert result["total"]["solvable"] == 12
    assert result["total"]["complete"] == 3
    groups = result["groups"]
    assert groups["wrong_trace"]["unique_added"] == 0
    assert groups["complete"]["first_reads"] == groups["complete"]["unique_reads"] == 0
    assert groups["one_missing"]["unique_completed"] == 4
    assert groups["one_missing"]["first_completed"] == 2
    assert groups["twins"]["unique_abstained"] == 8
    assert groups["twins"]["first_completed"] == 4
    assert groups["twins"]["explore_completed"] == 4
    assert groups["twins"]["explore_reads"] == 8
    assert result["total"]["explore_completed"] == 8
    assert result["total"]["explore_reads"] == 16
    assert groups["both_missing"]["first_added"] == 2
    assert groups["both_missing"]["first_completed"] == 0


def test_order_is_not_the_oracle_and_candidates_come_from_real_conflicts(monkeypatch):
    monkeypatch.setattr(exp.stages, "render", _render)
    monkeypatch.setattr(exp, "split_output", lambda page: (page, "metadata"))
    one = exp.Case("test", ("edgea", "upstreama"), ("edge",))
    pages, first, selected, original, outcomes, winners = exp._run(None, one)
    assert first == 1 and selected.issued == 2 and winners == {2}
    assert original == outcomes[None] == outcomes[1] and outcomes[2] == exp._NEED
    pages[1][0]["exclude_filter"] = "unrelated"
    assert exp._choice(pages)[1].state == "insufficient"

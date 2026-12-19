"""Whole-batch accounting without sending a truncated history to a reviewer."""

from copy import deepcopy

import pytest
from test_drift_first_verified import _example
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import drift_first_budget as budget


def _counted(messages):
    return [dict(m, token_count=i) for i, m in enumerate(messages, 1)]


def test_first_known_prefix_excludes_subsequent_actions_and_final_answer(monkeypatch):
    history = _counted(_raw([query(ADDRESS)], [query(IP, err=BAD_IP)], [query(ADDRESS)])["messages"])
    before = deepcopy(history)
    original = budget.decision_drift._completed_actions
    visits = []

    def capture(rows, t):
        assert rows[-1]["role"] == "tool" and rows == before[: len(rows)]
        assert sum(m["role"] == "assistant" for m in rows) == t
        visits.append(t)
        return original(rows, t)

    monkeypatch.setattr(budget.decision_drift, "_completed_actions", capture)
    case = budget.measure(history)
    assert case.first == 2 and visits == [1, 2]
    assert case.start + sum(case.batches) == sum(range(1, len(history)))
    assert history == before
    history[-1].update(content="changed terminal text", token_count=999999)
    assert budget.measure(history) == case


def test_ties_with_reverse_receipts_count_once_and_cannot_be_split():
    case = budget.measure(_counted(_example()["messages"]))
    assert case == budget.Investigation(1, (2 + 3 + 4,), 1)
    assert budget.retained(case, limit=9) == (0, 0)
    assert budget.retained(case, limit=10) == (1, 10)
    assert budget.schedule([case], "immediate", 10)["covered"] == 1
    assert budget.schedule([case], "handoff", 9)["covered"] == 0


@pytest.mark.parametrize("bad", [None, 0, -1, 1.0, True, "5", 2**63])
def test_bad_history_size_is_not_free(bad):
    rows = _counted(_example()["messages"])
    rows[-2]["token_count"] = bad
    assert budget.measure(rows) is None
    del rows[-2]["token_count"]
    assert budget.measure(rows) is None


def test_only_contiguous_complete_batches_fit_after_retaining_user_and_system():
    case = budget.Investigation(10, (2, 100, 5), 2)
    assert budget.retained(case, limit=8) == (0, 0)
    assert budget.retained(case, limit=17) == (1, 15)
    assert budget.retained(case, limit=114) == (1, 15)
    assert budget.retained(case, limit=115) == (2, 115)
    assert budget.retained(case, limit=117) == (3, 117)
    assert budget.tail([case], window=1)["lost_first"] == 1
    assert budget.tail([case], window=2)["kept_first_only_partial_history"] == 1
    assert budget.tail([case], window=3)["kept_everything"] == 1
    assert budget.tail([case], limit=14)["no_batch"] == 1
    assert budget.tail([case], limit=115)["kept_everything"] == 0


@pytest.mark.parametrize("kw", [{}, {"window": True}, {"limit": 0}, {"limit": 3, "window": 3}])
def test_one_positive_integer_limit_at_a_time(kw):
    with pytest.raises(ValueError):
        budget.retained(budget.Investigation(1, (1,), 1), **kw)


def test_charge_every_review_including_clean_runs_and_before_the_first_issue():
    cases = [budget.Investigation(10, (1,) * 9, 5), budget.Investigation(10, (1,) * 8, None)]
    fourth = budget.schedule(cases, 4)
    assert fourth == {
        "reviews": 4,
        "covered": 1,
        "no_finding_reviews": 2,
        "tokens": 64,
        "affected_tokens": 32,
        "no_finding_tokens": 32,
        "over_budget": 0,
    }
    assert budget.schedule(cases, 4, 14)["covered"] == 0
    assert budget.schedule(cases, 4, 14)["over_budget"] == 2
    assert budget.schedule(cases, 8)["tokens"] == 36
    assert budget.schedule(cases, "handoff")["tokens"] == 37
    triggered = budget.schedule(cases, "immediate")
    assert triggered["tokens"] == 15 and triggered["reviews"] == triggered["covered"] == 1
    assert budget.schedule(cases, "immediate", 14)["over_budget"] == 1


def test_periodic_checks_do_not_know_to_add_an_extra_call_before_handoff():
    case = budget.Investigation(10, (2,) * 9, 9)
    assert budget.schedule([case], 4)["covered"] == 0
    assert budget.schedule([case], 8)["covered"] == 0
    assert budget.schedule([case], "handoff")["covered"] == 1
    clean = budget.measure(_counted(_raw([query(ADDRESS)])["messages"]))
    assert clean.first is None and budget.schedule([clean], "immediate")["reviews"] == 0

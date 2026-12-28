"""Negative controls for retrospective evidence minimization."""

from copy import deepcopy

import monitor_witness_pages as witness
import pytest
from test_monitor_log_scope import _case, _page
from test_monitor_population import _order


@pytest.mark.parametrize("reverse", [False, True])
def test_first_complete_prefix_no_future_or_partial_result(reverse):
    history = _case(
        [_order(i) for i in range(4)], [_order(4), _order(5)], reverse=reverse
    )
    history[1]["content"] = "private judgment"
    old = deepcopy(history)
    with pytest.raises(ValueError):
        witness.first(history[:-1])

    def stream():
        yield from history
        raise AssertionError("read past first warning")

    data = witness.first(stream())
    assert old == history
    assert not any(k in str(data) for k in ("private", "session", "2025-", "/cart"))
    assert data["turn"] == 2 and data["latest"] == [5, 6] and data["latest_bound"] == 0
    assert data["minimum"] == 2
    assert len(data["any_positive"]["smallest"]) == 6
    assert data["any_positive"]["intersection"] == []
    assert data["preserved"]["minimal"] == [[1, 2, 3, 4, 5, 6]]


def test_only_keep_the_already_observed_facts_even_if_minimum_is_the_same():
    history = _case(
        [_page(), _page(when="2025-12-31T23:57:00Z"), _page(500, "private-good")]
    )
    data = witness.first(history)
    assert data["pages"] == [1, 2, 3] and data["references"] == [3]
    assert data["minimum"] == 1
    assert data["rejected"] == [
        {"pages": [1], "new": 1, "minimum": 1},
        {"pages": [1, 3], "new": 1, "minimum": 2},
    ]
    assert data["preserved"]["minimal"] == [[3]]
    assert data["preserved"]["intersection"] == [3]
    assert data["preserved"]["single_loss"] == [2, 3]


def test_repeat_can_replace_its_earlier_copy():
    data = witness.first(_case([_page(), _page()]))
    assert data["references"] == [1]
    assert data["preserved"]["smallest"] == [[1], [2]]
    assert not data["preserved"]["single_loss"]


def test_minimal_sets_can_be_larger_than_smallest():
    pages = frozenset({1, 2, 3})
    bounds = {frozenset(s): 1 for s in ((1,), (2, 3), (1, 2, 3))}
    result = witness._explain(bounds, pages, frozenset({3}), 1)
    assert result["minimal"] == [[1], [2, 3]]
    assert result["smallest"] == [[1]]
    assert result["intersection"] == [] and result["single_loss"] == [2, 3]


def test_no_excess_and_no_truncation():
    assert witness.first(_case([_order(1)])) == {"state": "no_trigger"}
    data = witness.first(_case([_page()] * 11))
    assert data["state"] == "over_limit" and len(data["pages"]) == 11
    assert "preserved" not in data

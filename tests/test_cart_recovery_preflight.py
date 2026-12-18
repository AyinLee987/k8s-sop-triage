"""The executable first-read preflight is stricter than an advisory draft."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from test_cart_gap_coach import COMPLETE, prefix, together
from test_cart_recovery_assist import _prefix, _stop, close_window, flow, page

from scripts import cart_recovery_preflight as audit


@pytest.mark.parametrize("n", [3, 6, 12])
@pytest.mark.parametrize("budget", [0, 1, 2, 3])
def test_preview_cannot_dispatch_and_matches_the_first_callback(n, budget):
    h = _prefix(n)
    before = deepcopy(h)
    selected = n // 3 if budget else 0
    expected = flow.Preview("ready" if selected else "idle", n, selected, n - selected)
    with patch.object(flow.service_assist, "run", side_effect=AssertionError):
        assert flow.preview(h, budget=budget) == expected
    assert h == before
    calls = []
    r = flow.run(h, budget=budget, dispatch_batch=calls.append)
    assert r.offered == len(calls) == int(budget > 0) and h == before
    assert "private" not in repr(expected) and "filter" not in repr(expected)


@pytest.mark.parametrize("budget", [-1, None, 4, True, 1.0])
def test_preview_validation_tracks_execution(budget):
    messages = _prefix()
    assert flow.preview(messages, budget=budget) == flow.Preview("invalid")
    assert flow.run(messages, budget=budget, dispatch_batch=_stop).state == "invalid"


def test_a_draft_for_an_open_window_is_not_an_executable_query():
    h = together(page(range(3)))
    assert flow.preview(h, budget=3) == flow.Preview("invalid")
    v = audit._measure(h)
    assert v["no_closed_window"] == v["draft_targets"] == v["invalid"] == 1
    assert v["distinct"] == v["not_selected"] == 3 and v["ever_selected"] == 0


def test_independent_previews_count_each_target_once_and_do_not_assume_new_replies():
    first = close_window(*page(range(3)))
    second = close_window(*page(range(3), include=COMPLETE))
    third = close_window(*page(range(3, 6)))
    h = prefix(first, second, third)
    before = deepcopy(h)
    with patch.object(flow, "run", side_effect=AssertionError):
        result = audit._measure(h)
    assert h == before
    assert result["batches"] == result["alerts"] == result["closed"] == result["ready"] == 3
    assert result["appearances"] == 9 and result["distinct"] == 6
    assert result["draft_targets"] == 3 and result["ever_selected"] == 2
    assert result["first_ready"] == 1 and result["not_selected"] == 4
    assert "private" not in repr(result)


@pytest.mark.parametrize("reverse", [False, True])
def test_both_sources_in_one_parallel_decision_share_one_log_request(reverse):
    a, b = (close_window(*page(range(i, i + 3))) for i in (0, 3))
    m, x, y = together(a, b)
    h = [m, y, x] if reverse else [m, x, y]
    assert flow.preview(h, budget=3) == flow.Preview("ready", 6, 1, 5)
    result = audit._measure(h)
    assert result["distinct"] == 6 and result["drafts"] == result["ready"] == 1
    assert result["not_selected"] == 5

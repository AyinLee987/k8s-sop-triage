"""Only clocks from the visible, selected completions in the same window apply."""

import pytest
from cart_clock_replay import OTHER, REGRESS, assess, assist, history
from test_cart_decision_link import _rows, _step
from test_cart_gap_coach import COMPLETE, prefix
from test_cart_recovery_assist import close_window, page

from triage import cart_decision


@pytest.mark.parametrize("kind", REGRESS + OTHER)
@pytest.mark.parametrize("omit", [True, False])
def test_previous_completions_guard_the_next_batch(kind, omit):
    assert assess(kind, omit) == (kind in OTHER)
    if kind in OTHER:
        assert assist(kind, omit) == ("checked", 3)
    elif kind == "parallel":
        # The lookup clock is the first contradiction. Its call still costs one.
        assert assist(kind, omit) == ("uncertain", 1)
    elif kind != "delayed":
        assert assist(kind, omit) == ("invalid", 0)


def test_even_a_later_lookup_cannot_validate_a_backwards_serial_source():
    messages = prefix(
        close_window(*page(range(3), include=COMPLETE), clock="2026-01-02T14:06:00Z"),
        close_window(*page(range(3))),
    )
    (draft,) = cart_decision.preview(messages, budget=1).queries
    add = _step(draft, 0, _rows(0), clock="2026-01-02T14:07:00Z")
    assert cart_decision.link(messages, add, budget=1) is None


@pytest.mark.parametrize("kind", ["parallel", "delayed"])
@pytest.mark.parametrize("omit", [True, False])
def test_overlap_is_not_a_serial_reversal_when_all_observations_precede_the_lookup(kind, omit):
    messages = history(kind, omit)
    (draft,) = cart_decision.preview(messages, budget=1).queries
    add = _step(draft, 0, _rows(0), clock="2026-01-02T14:06:00Z")
    view = cart_decision.link(messages, add, budget=1)
    assert len(view["recovered"]) == 1 and len(view["pending"]) == 2


def test_a_pending_target_only_matters_when_its_own_lookup_is_attempted():
    messages = history("unselected", False)
    a, b = cart_decision.preview(messages, budget=2).queries
    first = _step(a, 0, _rows(0), clock="2026-01-02T14:04:00Z")
    other = _step(b, 1, _rows(1), clock="2026-01-02T14:07:00Z")
    assert len(cart_decision.link(messages, first, budget=2)["recovered"]) == 1
    assert cart_decision.link(messages, first + other, budget=2) is None

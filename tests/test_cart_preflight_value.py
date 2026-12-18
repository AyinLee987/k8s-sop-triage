"""Separate the visible prefix from any later service, request or grade."""

from copy import deepcopy

import pytest
from test_cart_recovery_assist import close_window, page
from test_cart_reply_guards import _page as log
from test_cart_reply_guards import _raw
from test_cart_rpc_review import QUOTE, example
from test_service_decision import _exchange, _page

from scripts import cart_preflight_value as audit


def _case(name, mode, when):
    same = log(*example(QUOTE, "other"))
    gap = close_window(*page(range(3)))
    raw = _raw(same, gap)
    a, b, c, d = raw["messages"][:-1]
    prior, observed, saved = _exchange(*_page("service", mode, service=name), "check")
    if when == "same":
        a["tool_calls"].extend(c["tool_calls"])
        logs = [a, d, b]
    elif when == "later":
        logs = [c, d, a, b]
    else:
        logs = [a, b, c, d]
    history = [prior, observed, *logs]
    bindings = {s["tool_call_id"]: s for s in [saved, *raw["tool_calls"]]}
    return history, bindings


@pytest.mark.parametrize("mode", ["selector", "aligned"])
@pytest.mark.parametrize("name", audit._SERVICES)
@pytest.mark.parametrize("when", ["same", "prior", "later"])
def test_no_later_pair_used_for_a_first_read(name, mode, when):
    history, bindings = _case(name, mode, when)
    copy = deepcopy((history, bindings))
    prefix, turn, n = audit._at(history)
    assert n == 1 and turn == (3 if when == "prior" else 2)
    states = audit._state(prefix, turn, bindings)
    assert (history, bindings) == copy
    assert states["shippingservice"]["any_pair_seen"] == int(when != "later")
    assert states["shippingservice"]["prior_pair_seen"] == int(when == "prior")
    for service, row in states.items():
        assert row["service_observations"] == row["mapping_verified"] == int(service == name)
        assert row["different_selector"] == int(mode == "selector" and service == name)
        assert row["matching_selector"] == int(mode == "aligned" and service == name)
        assert row["slice_observations"] == 0 and row["slice_read"] == 1
        assert row["additional_reads"] == 2 - int(service == name)
        assert row["if_new_window_blocked"] == int(service == name)
        assert row["if_new_window_reads"] == 2 - int(service == name)
    assert "private" not in repr(states)


@pytest.mark.parametrize("label", ["0", "1", "check"])
def test_relevant_tool_archives_must_agree_with_visible_page(label):
    history, bindings = _case("cartservice", "aligned", "prior")
    prefix, turn, _ = audit._at(history)
    bindings[label]["result"]["data"] += "changed"
    with pytest.raises(ValueError):
        audit._state(prefix, turn, bindings)


def test_unseen_receipt_cannot_change_prior_comparison():
    history, bindings = _case("cartservice", "aligned", "later")
    prefix, turn, _ = audit._at(history)
    states = audit._state(prefix, turn, bindings)
    bindings.pop("0")
    assert audit._state(prefix, turn, bindings) == states

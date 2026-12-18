"""The boundary of a batch is its last received reply, regardless of issue order."""

import json
from itertools import permutations

import pytest
from test_cart_exclusion_retry import sample
from test_cart_gap_coach import filtered
from test_decision_log_windows_audit import _DONE, _ERROR, _page, _run
from test_log_recheck import _history

from scripts import decision_log_windows_audit as audit


@pytest.mark.parametrize("issuance", list(permutations(range(3))))
@pytest.mark.parametrize("arrival", list(permutations(range(3))))
@pytest.mark.parametrize("eligible", [True, False])
def test_advice_always_sees_all_and_only_this_batch(issuance, arrival, eligible):
    pages = [filtered(_DONE), _page(_DONE if eligible else _ERROR), _page({**_DONE, "http.req.id": "other"})]
    first, *rest = _history([pages[i] for i in issuance], [_page(_ERROR, _DONE)])
    messages = [first, *(rest[i] for i in arrival), *rest[3:-1]]
    stats = audit._measure(messages)
    assert stats["offered_gaps"] == stats["risk_completion"] == int(eligible)
    assert stats["later_rpc"] == 1 and stats["still_gap"] == 1
    assert stats["first_seen"] == 2 and stats["gaps"] == 2 and stats["turns"] == 2


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("order", [True, False])
def test_exclusion_does_not_inherit_truncation_from_a_sibling(reverse, order):
    initial = sample()
    row = json.loads(initial[1].splitlines()[0])
    group = [initial, _page(row, omitted=2)]
    stats = _run(group if order else group[::-1], reverse=reverse)
    assert stats["limited_gaps"] == stats["risk_ping"] == stats["offered_gaps"] == 1
    assert stats["limited_ping"] == 0


@pytest.mark.parametrize("reverse", [True, False])
def test_later_invalid_start_retires_pair_without_losing_completion(reverse):
    late = {**_DONE, "message": "request started"}
    stats = _run([_page(_ERROR, _DONE)], [_page(late)], reverse=reverse)
    assert stats["paired_retired"] == stats["same_page_rpc"] == 1 and stats["gaps"] == 0
    # Final state is an unpaired completion, never an original gap.
    row = _history([_page(_ERROR, _DONE)], [_page(late)])[:-1]
    _, view = audit._snapshot(audit.tool_coach._arrivals(row, latest_only=False))
    assert len(view) == 1 and not next(iter(view.values()))["rpc"]

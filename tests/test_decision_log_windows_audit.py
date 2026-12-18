"""Original visible-prefix decisions and later evidence are measured separately."""

from copy import deepcopy
from itertools import product

import pytest
from test_cart_reply_guards import _page
from test_cart_rpc_review import QUOTE, example
from test_log_recheck import _history

from scripts import decision_log_windows_audit as audit

_ERROR, _DONE = example(QUOTE, "private-request")
_CONFLICT = {**_DONE, "http.resp.status": 200}


def _run(*rounds, reverse=False, edit=None):
    prefix = _history(*rounds, reverse=reverse)[:-1]
    copy = deepcopy(prefix)
    counts = audit._measure(prefix, log_edit=edit)
    assert prefix == copy
    assert "private" not in repr(counts) and all(type(v) is int for v in counts.values())
    return counts


@pytest.mark.parametrize("reverse,omitted,edit", tuple(product((True, False), (0, 2), (None, 1, 2))))
@pytest.mark.parametrize("after", ["same", "split", "pair", "conflict"])
def test_cannot_backdate_a_subsequent_resolution_or_conflict(reverse, omitted, edit, after):
    first = [_page(_DONE, omitted=omitted), _page(_DONE)]
    later = {
        "same": [_page(_DONE)],
        "split": [_page(_ERROR)],
        "pair": [_page(_ERROR, _DONE)],
        "conflict": [_page(_CONFLICT)],
    }[after]
    counts = _run(first, later, reverse=reverse, edit=edit)
    assert counts["turns"] == 2 and counts["logs"] == 3
    assert counts["first_batches"] == counts["first_seen"] == counts["gap_batches"] == counts["gaps"] == 1
    assert counts["limited_gaps"] == counts["limited_pages"] == int(bool(omitted))
    assert counts["before_log_edit"] == int(edit is None or edit > 1)
    assert counts["gap_retired"] == int(after == "conflict")
    assert counts["later_rpc"] == int(after == "pair")
    assert counts["still_gap"] == int(after in ("same", "split"))
    assert not counts["same_page_rpc"]


@pytest.mark.parametrize("reverse,conflict", tuple(product([True, False], repeat=2)))
def test_siblings_are_checked_together_and_never_combined_into_an_rpc_pair(reverse, conflict):
    a, b = _page(_DONE), _page(_ERROR, _DONE)
    c = _page(_CONFLICT if conflict else _DONE)
    result = _run([a, b], [c], reverse=reverse)
    assert result["same_page_rpc"] == 1 and result["paired_retired"] == int(conflict)
    assert not result["gaps"] and not result["still_gap"]
    result = _run([a, c], reverse=reverse)
    assert result["gaps"] == int(not conflict)


def test_no_partial_batch():
    prefix = _history([_page(_DONE), _page(_ERROR)])[:-2]
    with pytest.raises(ValueError):
        audit._measure(prefix)

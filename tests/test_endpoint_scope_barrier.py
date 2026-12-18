"""Never reuse a stale jq-index receipt across alternate empty selector spellings."""

from copy import deepcopy
from itertools import product

import pytest
from test_decision_ports import _selector
from test_endpoint_dispatch import SECOND, _bad, _choices, _filtered, _prefix
from test_endpoint_query import ADDRESS, OK, query

from triage import decision_drift, decision_review, dispatch_review

_CASES = tuple(product(("field_selector", "label_selector"), (None, "")))


def _verify(batches, expected):
    h, ids = _prefix(*batches)
    saved = deepcopy(h)
    (choice,) = _choices(h, ids)
    issue = decision_drift.pending(h, compacted=False)
    assert bool(issue["events"]) == expected
    assert (choice.status == "offer") == expected
    assert (choice.expression is not None) == expected
    plans = dispatch_review.plan(h, static_checks=True)
    assert any(x.summary["action"] == "preview" for x in plans.items) == expected
    assert (decision_review.review(h)["candidate"]["state"] == "candidate") == expected
    assert h == saved


@pytest.mark.parametrize("key,value", _CASES)
@pytest.mark.parametrize("position", ["recent", "parallel_first", "parallel_last", "older", "different"])
def test_only_later_or_concurrent_possible_correction_shadows_an_error(key, value, position):
    def current(item):
        return _selector(item, key, value, None)

    expr = _filtered(ADDRESS, "elsewhere") if position == "different" else ADDRESS
    alternate = _selector(query(expr, OK), key, "" if value is None else None, None)
    previous, pending = current(_bad()), current(query(SECOND))
    groups = {
        "recent": [[previous], [alternate]],
        "parallel_first": [[alternate, previous]],
        "parallel_last": [[previous, alternate]],
        "older": [[alternate], [previous]],
        "different": [[previous], [alternate]],
    }
    _verify([*groups[position], [pending]], position in ("older", "different"))


@pytest.mark.parametrize("key,value", _CASES)
def test_alternate_receipt_can_only_veto_not_promote(key, value):
    previous = _selector(_bad(), key, value, None)
    pending = _selector(query(SECOND), key, "" if value is None else None, None)
    _verify([[previous], [pending]], False)


@pytest.mark.parametrize("key,value", _CASES)
def test_unparsed_peer_with_alternate_empty_selector_blocks_a_preview(key, value):
    previous = _selector(_bad(), key, value, None)
    peer = _selector(query(".items[]|keys", []), key, "" if value is None else None, None)
    pending = _selector(query(SECOND), key, value, None)
    _verify([[previous], [peer], [pending]], False)

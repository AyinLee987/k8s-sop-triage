"""A contradictory filter is visible before the first request, even if no .ip is accessed."""

import json
from copy import deepcopy
from itertools import product

import pytest
from field_selector_notice import inspect, record, trial
from test_dispatch_outcomes import _audit, _checked
from test_endpoint_dispatch import FIRST, _bad
from test_endpoint_query import query
from test_tool_localization_query import _raw

from triage import decision_pair, decision_review, dispatch_draft

_KEY = "kubernetes.io/service-name"
_FILTER = f'.metadata.labels["{_KEY}"]=="cartservice"'


@pytest.mark.parametrize(
    "spec", list(product(trial._SERVICES, (True, False), trial._KINDS, (True, False), (True, False)))
)
def test_precedence_and_no_unearned_confirmation(spec):
    raw = record(*spec)
    conflict, index = spec[1], spec[-1]
    assert inspect(raw) == ("selector_conflict" if conflict else "address_index" if index else "none")
    before = raw["messages"][:-2]
    decision = decision_review.review(before)
    if conflict:
        (hint,) = decision["notices"]
        assert "不能据此" in hint["advice"] and hint["prior"] == [] and hint["issued"] == hint["position"] == 1
        assert "shippingservice" not in str(decision)
        assert not dispatch_draft.prepare(before, static_checks=True).positions
        assert _audit(raw)["rows"][0]["static_outcome"] == "no_diagnostic"
    assert bool(decision_pair.inspect(raw["messages"][:-1])["matches"]) == (index and not conflict)


def _call(condition, selector, *, error=False, rows=(), wrapped=False):
    text = FIRST.replace("|", f"|select({condition})|", 1)
    if wrapped:
        text = "[" + text + "]"
    call = _bad(text) if error else query(text, rows)
    result = call["result"]
    data = json.loads(result["data"])
    result["params"]["label_selector"] = data["scope"]["label_selector"] = selector
    result["data"] = json.dumps(data)
    return call


@pytest.mark.parametrize(
    "selector,condition,expected",
    [
        (_KEY + "=paymentservice", _FILTER, True),
        (_KEY + "!=cartservice", _FILTER, True),
        (_KEY + "=cartservice", _FILTER, False),
        (_KEY + "=paymentservice", _FILTER + ' or .metadata.name=="one"', False),
        (_KEY + "=paymentservice", _FILTER + ' or .metadata.labels["zone"]=="west"', False),
        (None, _FILTER, False),
    ],
)
def test_conflict_must_be_provable_for_the_actual_request(selector, condition, expected):
    item = _call(condition, selector)
    before = _raw([item])["messages"][:-2]
    saved = deepcopy(before)
    assert decision_review.review(before)["notices"][0]["reason"] == (
        "selector_conflict" if expected else "address_index"
    )
    assert before == saved


@pytest.mark.parametrize(
    "rows,wrapped,error",
    [
        ([], False, True),
        ([{"hosts": ["192.0.2.2"]}], False, False),
        ([[{"hosts": []}]], True, False),
        ([[]], False, False),
    ],
)
def test_impossible_rows_or_index_failures_do_not_confirm_the_filter(rows, wrapped, error):
    item = _call(_FILTER, _KEY + "=paymentservice", error=error, rows=rows, wrapped=wrapped)
    row = _checked(item)
    assert row["static_reason"] == "selector_conflict" and row["static_outcome"] == "unverified"
    assert not decision_pair.inspect(_raw([item])["messages"][:-1])["matches"]

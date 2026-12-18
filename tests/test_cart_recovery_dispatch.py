"""Check the independent log and destination assertions, without Holmes dependencies."""

import json
import re
from dataclasses import replace

import pytest
from test_cart_recovery_assist import CART, CONVERT, QUOTE, _trial

from scripts import cart_recovery_dispatch as study


@pytest.mark.parametrize("style,limit,ids", [("exclusion", 60, range(9)), ("completion", 6, range(3, 5))])
def test_recovery_scope_matches_only_expected_targets(style, limit, ids):
    first, later = study._requests(style)
    assert first["limit"] == limit and later["exclude_filter"] is None
    assert {**first, "exclude_filter": None, "filter": later["filter"]} == later
    matches = re.compile(later["filter"], re.IGNORECASE).search
    for i in (*range(10), 30, 40):
        for msg in ("request started", "request error", "request complete", "probe"):
            row = {"http.req.id": f"synthetic-{i}", "message": msg}
            assert bool(matches(json.dumps(row))) == (i in ids and msg != "probe")
            assert not matches(json.dumps({**row, "http.req.id": f"Synthetic-{i}"}))


def _result(case, mode):
    reason = {"read": CART, "quote": QUOTE, "convert": CONVERT}[case]
    result, _, _ = _trial([reason, reason], mode=mode)
    return replace(
        result,
        evidence=tuple(
            replace(w, error_line=2 * i + 1, completion_line=2 * i + 2) for i, w in enumerate(result.evidence)
        ),
    )


@pytest.mark.parametrize("case", ["read", "quote", "convert"])
@pytest.mark.parametrize("mode", study.control._MODES)
def test_check_destination_and_mapping(case, mode):
    result = _result(case, mode)
    assert study._score("completion", case, mode, result, {"reads": 3}) == study.window._truth(mode)


@pytest.mark.parametrize(
    "change", ["service", "method", "line", "lookup", "pending", "selector", "cost", "mode", "basis", "issued"]
)
def test_invalid_evidence_fails_even_with_expected_service(change):
    result = _result("read", "aligned")
    w, second = result.evidence
    cost = {"reads": 3}
    summary = result.check.summary
    mode = "aligned"
    if change == "service":
        result = replace(result, service="currencyservice")
    if change in ("method", "line", "lookup"):
        fields = {
            "method": {"rpc": "cartservice.EmptyCart"},
            "line": {"original_line": 2},
            "lookup": {"lookup_call": 1},
        }
        result = replace(result, evidence=(replace(w, **fields[change]), second))
    if change == "pending":
        result.counts["pending"] = 0
    if change == "selector":
        summary["selector"] = "different"
    if change == "cost":
        cost["reads"] = 2
    if change == "mode":
        mode = "slice_port"
    if change == "basis":
        summary["slice_basis"] = 3
    if change == "issued":
        summary["evidence"]["slice"][0]["issued"] = 3
    with pytest.raises(ValueError):
        study._score("completion", "read", mode, result, cost)


@pytest.mark.parametrize(
    "case,state", [("mixed", "ambiguous"), ("probes", "unresolved"), ("conflict", "conflict")]
)
def test_controls_require_stopping_after_one_lookup(case, state):
    field = {"mixed": "recovered", "probes": "unresolved", "conflict": "conflict"}[case]
    counts = {"pending": 0, "unresolved": 0, "conflict": 0, "recovered": 0}
    counts[field] = 9
    res = study.cart_recovery_assist.Result(state, 1, counts)
    assert study._score("exclusion", case, "selector", res, {"reads": 1}) == state
    with pytest.raises(ValueError):
        study._score("exclusion", case, "selector", replace(res, service="cartservice"), {"reads": 1})
    with pytest.raises(ValueError):
        study._score("exclusion", case, "selector", res, {"reads": 2})

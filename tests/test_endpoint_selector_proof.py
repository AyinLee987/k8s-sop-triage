"""The selector and the inline predicate must admit a witness before editing a query."""

from copy import deepcopy

import pytest
from test_decision_ports import _selector
from test_endpoint_dispatch import CORRECT, FIRST, SECOND, _bad
from test_endpoint_retry import GUARDED, ITERATE, query
from test_tool_localization_query import _raw

from triage import (
    decision_drift,
    decision_pair,
    dispatch_draft,
    endpoint_groups,
    endpoint_progress,
    endpoint_repair,
    endpoint_scope,
    endpoint_slice_preview,
    query_outcome,
    query_preflight,
    tool_coach,
    tool_followup,
    trajectory,
)

_EQ = '.metadata.labels["app"]=="bar"'
_OTHER = '.metadata.labels["zone"]=="west"'
_PATTERN = '.metadata.labels["app"]|test("^ba")'
_CASES = [
    ("app in (bar)", _EQ, True),
    ("app in (foo, bar)", _EQ, True),
    ("app notin (foo)", _EQ, True),
    ("app in (foo)", _EQ, False),
    ("app notin (foo,bar)", _EQ, False),
    ("app in (foo, bar),app!=bar", _EQ, False),
    ("app in (foo, bar),app in (baz,foo)", _EQ, False),
    ("app in (foo, bar),app in (baz,bar)", _EQ, True),
    ("app in (foo,bar),app notin (bar,foo)", _OTHER, False),
    ("!app,app in (foo)", _OTHER, False),
    ("!app,app notin (foo)", _OTHER, True),
    ("region in (zone,west)", _OTHER, True),
    ("app in (foo)", _EQ + " or " + _OTHER, True),
    ("app in (foo),zone notin (west)", _EQ + " or " + _OTHER, False),
    ("app in (foo,xyz)", _PATTERN, False),
    ("app in (foo,bar)", _PATTERN, True),
    ("app in (foo,bar),app=foo", _PATTERN, False),
    ("app in (foo,bar),app=bar", _PATTERN, True),
    ("app=foo", _EQ, False),
    ("app=bar", _EQ, True),
    ("app in (bar,)", _EQ, False),
    ("app in ((bar))", _EQ, False),
    ("app in (bar),bad op", _EQ, False),
]


def _item(selector, condition, expr, ports=False):
    text = expr.replace(".items[]", f".items[]|select({condition})", 1)
    item = query(text, err=ITERATE) if ports else _bad(text)
    return _selector(item, "label_selector", selector, selector)


@pytest.mark.parametrize("selector,condition,eligible", _CASES)
def test_only_feasible_scope_supports_the_address_diagnostic(selector, condition, eligible):
    raw = _raw([_item(selector, condition, FIRST)], [_item(selector, condition, SECOND)])
    saved = deepcopy(raw)
    h = raw["messages"]
    assert (
        dispatch_draft.prepare(h[:-2], projections_only=True, static_checks=True).state == "ready"
    ) == eligible
    assert bool(decision_drift.pending(h[:-2], compacted=False)["events"]) == eligible
    for i in (4, 6):
        (note,) = tool_coach.advise(h[:i])
        assert (note.params is not None) == eligible
        assert bool(decision_pair.inspect(h[:i])["matches"]) == eligible
    check = decision_drift.locate(h, compacted=False)
    assert len(check["errors"]) == 2
    request = h[2]["tool_calls"][0]
    reason = query_preflight.risk(request, 1, 1)
    state = query_outcome.assess(request, h[3], raw["tool_calls"][0], issued=1, turn=1, reason=reason)
    assert (state == "exact") == eligible
    assert raw == saved


@pytest.mark.parametrize("selector,condition,eligible", _CASES)
def test_port_source_requires_feasible_scope(selector, condition, eligible):
    item = _item(selector, condition, GUARDED, True)
    raw = _raw([item])
    h = raw["messages"]
    rows = decision_drift.locate(h, compacted=False).get("port_checks", [])
    assert bool(rows) == eligible
    (notice,) = tool_coach.advise(h[:-1])
    assert (notice.params is not None) == eligible
    (proposal,) = endpoint_repair.proposals(raw, trajectory.review(raw))
    assert (proposal.params is not None) == eligible
    (group,) = endpoint_progress.at_decision(h[:-1])
    assert group["new_errors"] == [1] and not group["pages"]
    assert proposal.scope_unverified == (not eligible)
    assert any(p.params is not None for p in endpoint_slice_preview.at_decision(h[:-1])) == eligible


@pytest.mark.parametrize("value,valid", [("foo", True), ("bar", True), ("unlisted", False), (None, False)])
def test_projected_label_and_missing_label_must_obey_inclusion(value, valid):
    rules = endpoint_scope._label_constraints("app in (foo,bar)")
    values = {("label", "app"): value}
    if valid:
        endpoint_scope._check_labels(values, rules)
    else:
        with pytest.raises(ValueError):
            endpoint_scope._check_labels(values, rules)
    endpoint_scope._check_labels({}, rules)
    with pytest.raises(ValueError):
        endpoint_scope._check_labels({("labels",): {}}, rules)


def test_all_possible_values_covered_requires_the_entire_page():
    rules = endpoint_scope._label_constraints("app in (bar,baz,bat),app notin (bat)")
    choices = [(("label", "app"), v) for v in ("bar", "baz")]
    assert endpoint_scope._selection(choices, rules, set(), 2, 2) == set(choices)
    with pytest.raises(ValueError):
        endpoint_scope._selection(choices, rules, set(), 2, 1)
    with pytest.raises(ValueError):
        endpoint_scope._test_filter(("app", "^ba"), rules, 2, 1)
    assert endpoint_scope._test_filter(("app", "^bar$"), rules, 2, 1)


def test_notin_does_not_require_a_value():
    rules = endpoint_scope._label_constraints("app notin (bar,baz)")
    endpoint_scope._check_labels({("labels",): {}}, rules)
    with pytest.raises(ValueError):
        endpoint_scope._check_labels({("label", "app"): "bar"}, rules)


@pytest.mark.parametrize("selector,eligible", [("app in (bar,baz)", True), ("app in (bar,)", False)])
@pytest.mark.parametrize("together", [True, False])
def test_hold_retains_the_error_without_accepting_a_fuzzy_recovery(selector, eligible, together):
    error = _item(selector, _EQ, FIRST)
    expr = CORRECT.replace(".items[]", f".items[]|select({_EQ})", 1)
    item = _selector(query(expr, [{"peers": ["192.0.2.1"]}]), "label_selector", selector, selector)
    raw = _raw([error, item]) if together else _raw([error], [item])
    h = raw["messages"]
    (audit,) = tool_followup.audit(raw)["rows"]
    assert bool(audit["followups"]) == (eligible and not together)
    for detailed in (True, False):
        (group,) = endpoint_groups.inspect(raw, detailed=detailed)["groups"]
        assert group["first_full"] == ([2] if eligible else [])
    latest = endpoint_progress.at_decision(h[:-1])
    assert bool(latest) == (eligible or together)
    if latest:
        assert latest[0]["first_full"] == ([2] if eligible else [])

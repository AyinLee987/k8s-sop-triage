"""Only the supported static label grammar can verify pattern-filtered address fields."""

import pytest
from field_pattern_replay import _trial, trials
from test_endpoint_projected_scope import _expect, _page

from triage import endpoint_scope


@pytest.mark.parametrize("kind,selector,predicate,count,total,wrapped", tuple(trials()))
def test_pattern_checks_after_adoption_and_recheck(kind, selector, predicate, count, total, wrapped):
    state = {"valid": "complete", "empty": "absent"}.get(kind, "unverified")
    assert _trial(selector, predicate, count, total, wrapped) == state


@pytest.mark.parametrize(
    "labels,ok",
    [(None, False), ({}, False), ({"zone": "cart"}, False), ({"app": "pay"}, False), ({"app": "cart"}, True)],
)
@pytest.mark.parametrize("wrapped", [True, False])
def test_a_full_projected_map_can_disprove_an_omitted_alias(labels, ok, wrapped):
    raw = _page(
        "meta:.metadata.labels", {"meta": labels}, '.metadata.labels["app"]|test("^cart$")', wrapped=wrapped
    )
    _expect(raw, ok)


@pytest.mark.parametrize("expr", [".?", ".*", "^a$|", "^", "[a-z]", "^a(b|c)", "a|.*", "^a$||^b$"])
def test_never_fall_back_to_the_user_expression(expr):
    with pytest.raises(ValueError):
        endpoint_scope._branches(expr)


@pytest.mark.parametrize("selector", ["app=", "app==pay", "app!=cart", "app!=pay,app!=cart", "!app"])
def test_exact_pattern_matches_only_admissible_objects(selector):
    rules = endpoint_scope._label_constraints(selector)
    if selector in {"app==pay", "app!=cart"}:
        assert endpoint_scope._test_filter(("app", "^pay$|^cart$"), rules, 1, 1)
    else:
        with pytest.raises(ValueError):
            endpoint_scope._test_filter(("app", "^pay$|^cart$"), rules, 1, 1)


@pytest.mark.parametrize("period", ["[.]", r"\."])
@pytest.mark.parametrize("label", ["chosen.ports", "chosen-ports", "chosenXports", "CHOSEN.ports"])
def test_label_period_is_literal_not_a_wildcard(period, label):
    pattern = f"^chosen{period}ports$"
    terms = endpoint_scope._branches(pattern)
    assert endpoint_scope._matches(terms, label) == (label == "chosen.ports")
    rules = endpoint_scope._label_constraints("suite.ip=" + label)
    count = int(label == "chosen.ports")
    assert endpoint_scope._test_filter(("suite.ip", pattern), rules, 1, count)
    with pytest.raises(ValueError):
        endpoint_scope._test_filter(("suite.ip", pattern), rules, 1, 1 - count)


@pytest.mark.parametrize("expr", ["^chosen.ports$", "[a.]", "[..]", "^a[.]b.$", "^a\\\\.b$"])
def test_period_support_does_not_accept_other_character_classes(expr):
    with pytest.raises(ValueError):
        endpoint_scope._branches(expr)

"""API constraints still apply when the projection deliberately omits the label."""

import pytest
from field_selector_replay import _A, _B, _KEY, _SEL, _ZONE, _cases, _trial

from triage import endpoint_scope as scope


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("kind,selector,predicate,count,total", tuple(_cases()))
def test_actual_adoption_and_next_equivalent_read(kind, selector, predicate, count, total, wrapped):
    expected = "complete" if kind == "compatible" else "unverified"
    assert _trial(selector, predicate, count, total, wrapped) == expected


@pytest.mark.parametrize(
    "selector,predicate,expected",
    [
        (_SEL, _A, "unverified"),
        (_SEL, _A + " or " + _ZONE, "unverified"),
        (_SEL, _B, "absent"),
        (_SEL, _ZONE, "absent"),
        (None, _A, "absent"),
    ],
)
def test_wrapped_empty_projection_cannot_hide_a_required_row(selector, predicate, expected):
    assert _trial(selector, predicate, 0, 2, True) == expected


@pytest.mark.parametrize(
    "selector,actual,ok",
    [
        ("x=", None, False),
        ("x=", "", True),
        ("x!=", "", False),
        ("x!=", None, True),
        ("x", "", True),
        ("x", None, False),
        ("!x", "", False),
        ("!x", None, True),
        ("x=,x!=", "", False),
        ("x=,x", "", True),
        ("x=,!x", None, False),
        ("!x,x!=a", None, True),
        ("x,!x", None, False),
        ("x!=a,x==a", "a", False),
        ("team in (x,y),app=ok", None, True),
    ],
)
def test_missing_and_empty_values_are_distinct(selector, actual, ok):
    values = {("label", "x"): actual}
    try:
        scope._check_labels(values, scope._label_constraints(selector))
    except ValueError:
        assert not ok
    else:
        assert ok


@pytest.mark.parametrize(
    "selector,predicate,expected",
    [
        (_SEL, _B + ' or .metadata.name=="one"', "unverified"),
        (_SEL, _B + ' or .metadata.name=="one" or .metadata.name=="two"', "complete"),
        (_SEL, _A + ' or .metadata.name=="one"', "complete"),
        (_KEY + "!=paymentservice", _A + " or " + _ZONE, "complete"),
    ],
)
def test_only_remaining_disjuncts_can_account_for_unprojected_objects(selector, predicate, expected):
    assert _trial(selector, predicate, 2, 2, False) == expected

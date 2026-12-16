"""Changing several predicates at once, with a fixed input and no archived queries."""

import copy
import json

import pytest
from test_log_stages import ARGS, page

from scripts import log_empty_controls
from triage import log_retry_bounds as bounds
from triage import log_stages

OLD = {
    **ARGS,
    "filter": "error",
    "exclude_filter": "null",
    "start_time": "2025-12-31T23:59:58Z",
    "end_time": "2025-12-31T23:59:59Z",
    "limit": 1,
}
ALL = {"start_time": None, "end_time": None}
CNTS = {"total": 5, "matched": 3, "excluded": 1}


@pytest.mark.parametrize(
    "include,exclude,expected",
    [
        ("null", None, [1, 3]),
        ("null", "error", [0, 2]),
        ("error|null", "NULL", [2, 2]),
        ("Error", "err", [0, 0]),
        ("ERR|fail", "NULL|Err|FAIL", [0, 0]),
        ("error", "null|n", [0, 2]),
        ("ERROR|ERR", "error", [0, 2]),
        (None, "err", [0, 2]),
        (None, None, [5, 5]),
        ("error", None, [3, 3]),
        ("error", "null", [2, 2]),
    ],
)
def test_predicate_swaps_and_containment_before_the_limit(include, exclude, expected):
    after = {**OLD, **ALL, "filter": include, "exclude_filter": exclude}
    initial = copy.deepcopy((OLD, after))
    assert bounds.assess(OLD, after, **CNTS) == {"bounds": expected, "clock": "unbounded", "opaque": False}
    assert (OLD, after) == initial


@pytest.mark.parametrize(
    "first,second,clock,expected",
    [
        (OLD, {"limit": 99}, "same", [0, 0]),
        (OLD, {"exclude_filter": None}, "same", [0, 1]),
        (OLD, {"end_time": "2026-01-01T00:00:00Z"}, "extends", [0, 2]),
        (OLD, {"start_time": "2026-01-01T00:00:02Z", "end_time": "2026-01-01T00:00:03Z"}, "extends", [0, 2]),
        (OLD, {"start_time": "2025-12-31T23:59:58.700Z"}, "unknown", [0, 2]),
        (OLD, {"start_time": "-60", "end_time": None}, "moving", [0, 2]),
        (ARGS, {}, "moving", [0, 2]),
        (ARGS, OLD, "moving", [0, 4]),
        ({**OLD, "start_time": "2025-12-31T23:59:58.300Z"}, {}, "same", [0, 0]),
        ({**OLD, "start_time": "1969-12-31T23:59:58Z"}, {}, "unknown", [0, 2]),
    ],
)
def test_do_not_assume_moving_or_rounded_window_equivalence(first, second, clock, expected):
    facts = bounds.assess(first, {**first, **second}, **CNTS)
    assert facts["bounds"] == expected and facts["clock"] == clock


def test_adding_a_window_leaves_earlier_text_rejects_unobserved():
    first = {**OLD, **ALL}
    current = {**OLD, "exclude_filter": None}
    assert bounds.assess(first, current, total=5, matched=3, excluded=3) == {
        "bounds": [0, 3],
        "clock": "added",
        "opaque": False,
    }


def test_reuse_exact_opaque_filters_without_executing_or_lowercasing_them(monkeypatch):
    def stop(*a, **kw):
        pytest.fail("no compilation of archived patterns")

    monkeypatch.setattr(bounds.re, "compile", stop)
    pattern = r"(?-i:Error)(a+)+$"
    prior = {**OLD, "filter": pattern}
    same = bounds.assess(prior, {**prior, "limit": 999}, **CNTS)
    assert same["bounds"] == [0, 0] and same["opaque"]
    other = bounds.assess(prior, {**prior, "filter": pattern.lower()}, **CNTS)
    assert other["bounds"] == [0, 2] and other["opaque"]
    identical = bounds.estimate(OLD, {**prior, "exclude_filter": pattern}, **CNTS)
    assert identical == [0, 0]
    for needle in (pattern, ARGS["pod_name"], OLD["start_time"]):
        assert needle not in json.dumps(other)


@pytest.mark.parametrize(
    "change",
    [
        {"namespace": "other"},
        {"pod_name": "frontend-anything"},
        {"filter": []},
        {"limit": True},
        {"limit": 0},
        {"start_time": "-60"},
        {"end_time": OLD["start_time"]},
        {"extra": False},
    ],
)
def test_only_same_target_and_compatible_scopes(change):
    with pytest.raises(ValueError):
        bounds.estimate(OLD, {**OLD, **change}, **CNTS)


@pytest.mark.parametrize(
    "args,counters",
    [
        ({}, {"total": True}),
        ({}, {"matched": 2.0}),
        ({}, {"excluded": 4}),
        ({}, {"matched": 7}),
        ({"filter": None}, {}),
        ({"exclude_filter": None}, {}),
        (ALL, {}),
        ({"exclude_filter": "err"}, {}),
        ({"filter": "NULL"}, {}),
    ],
)
def test_reject_impossible_earlier_counts(args, counters):
    with pytest.raises(ValueError):
        bounds.estimate({**OLD, **args}, OLD, **{**CNTS, **counters})


def test_empty_input_stays_empty_on_that_snapshot_alone():
    assert bounds.estimate(OLD, {**OLD, **ALL}, total=0, matched=0, excluded=0) == [0, 0]


@pytest.mark.parametrize(
    "field,name", [("filter", "include"), ("exclude_filter", "exclude"), ("start_time", "window")]
)
def test_single_removal_agrees_with_the_existing_counterfactual(field, name):
    params, text = page(5, 3, 1, **OLD)
    row = log_stages.parse_page(params, text)
    updated = {**params, **(ALL if name == "window" else {field: None})}
    assert bounds.estimate(params, updated, **CNTS) == row["bounds"]["without_" + name]


def test_each_fixed_snapshot_control_is_inside_the_bounds():
    def params(case, span):
        return {
            **OLD,
            "filter": case.include,
            "exclude_filter": case.exclude,
            "limit": case.limit,
            "start_time": log_empty_controls.pinned._at(span[0]),
            "end_time": log_empty_controls.pinned._at(span[1]),
        }

    checks = 0
    for trials in log_empty_controls._controls().values():
        initial, original, counts = trials["baseline"]
        if counts[4]:
            continue
        for name, (new, span, expected) in trials.items():
            if name == "baseline" or initial.rows != new.rows:
                continue
            result = bounds.assess(
                params(initial, original),
                params(new, span),
                total=counts[0],
                matched=counts[1],
                excluded=counts[2],
            )
            lo, hi = result["bounds"]
            assert lo <= expected[1] - expected[2] - expected[3] <= hi
            checks += 1
    assert checks == 14

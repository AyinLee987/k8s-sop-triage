"""A caution from report text does not authenticate a numbered source."""

from copy import deepcopy

import pytest
from test_claim_focus_guards import _answer, base
from test_failure_timing import cart
from test_incident_latency import sample
from test_latency_filters import selected
from test_refusal_witness_choice import REQ, _copies, _page, _rows

from triage import trajectory


def _case(card, first, *other):
    raw = sample(card, first=first, other=list(other))
    if not card:
        report = trajectory.parse_report(raw)
        report["root_causes"][1]["cause"] = "发布期间有短暂错误"
        _answer(raw, report)
    return raw


def _check(raw, card, calls):
    before = deepcopy(raw)
    code = "refusal_baseline" if card else "transient_scope"
    found = [f for f in trajectory.review(raw)["findings"] if f["code"] == code]
    assert raw == before
    assert len(found) == 1
    assert found[0]["claim"] == "root_causes.1" and found[0]["action"] == "check"
    assert found[0]["calls"] == calls


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "include,exclude,ok",
    [
        ("request", "health", True),
        ("visa_electron", "health", False),
        ("request", "complete", False),
        ("request", "[0-9]", False),
    ],
)
def test_check_the_only_matching_source_before_citing(card, reverse, include, exclude, ok):
    rows = _rows() if card else cart()
    raw = _case(card, selected(rows, include, exclude))
    if reverse:
        raw["tool_calls"].reverse()
    _check(raw, card, [1 + reverse] if ok else [])


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("reverse", [False, True])
def test_unusable_distinct_candidate_cannot_create_a_unique_source(card, reverse):
    rows = _rows() if card else cart()
    other = [{**row, REQ: row[REQ] + "-other"} for row in rows]
    first, second = _page(*rows), selected(other, "absent")
    if reverse:
        first, second = second, first
    _check(_case(card, first, second), card, [])


@pytest.mark.parametrize("mode", ["retry", "already", "both", "neither"])
def test_a_verified_duplicate_is_still_just_one_candidate(mode):
    a, b, want = _copies(mode)
    _check(_case(True, a, b), True, [want] if want else [])


def test_a_bare_page_can_still_support_a_single_observation():
    _check(base(True), True, [1])

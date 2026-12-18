"""Use the other endpoint as the anchor and keep query time distinct from event time."""

import json
from copy import deepcopy

import pytest
from test_clock_evidence import ORDER, example, inspect, logs, stamp
from test_log_coverage import page

from triage import log_pages
from triage.log_time import NS, timestamp_ns

_NOW = "2027-02-03T03:05:20Z"
_ANCHOR = "2027-02-03T03:04:50Z"
_T = timestamp_ns(_NOW)
_CLOCK = f"- Query executed at: {_NOW} (UTC)"


def _window(left, right, *, clock=_CLOCK):
    params = {
        "start_time": left,
        "end_time": right,
        "pod_name": "frontend-private",
        "namespace": "boutique",
    }
    footer = f"{clock}\n- Log time range: {left} (UTC) to {right} (UTC)"
    return params, footer


@pytest.mark.parametrize(
    "left,right,first,last",
    [
        ("-60", "-30", -90, -30),
        ("-30", "-60", -90, -60),
        ("-1", "-1", -2, -1),
        ("-60", _ANCHOR, -90, -30),
        (-60, _ANCHOR, -90, -30),
        ("-60", "2027-02-03T04:04:50+01:00", -90, -30),
        (_ANCHOR, "-60", -90, -30),
        ("-86400", "-86400", -172800, -86400),
    ],
)
def test_inclusive_edges_and_first_ineligible_instant(left, right, first, last):
    args, footer = _window(left, right)
    start, end = _T + first * NS, _T + last * NS
    before = deepcopy(args)
    assert log_pages._time_bounds(args, footer, True) == (start, end, end - start)
    assert log_pages.times_fit(args, footer, start, end)
    assert not log_pages.times_fit(args, footer, start - 1, end)
    assert not log_pages.times_fit(args, footer, start, end + 1)
    assert log_pages.visible_times(args, footer, [start - 1, start, end, end + 1]) == {
        start,
        end,
    }
    assert args == before


@pytest.mark.parametrize(
    "left,right",
    [
        ("-60", "-30"),
        ("-30", "-60"),
        ("-60", _ANCHOR),
        (_ANCHOR, "-60"),
    ],
)
def test_relative_clock_needs_an_anchor_and_rejects_inconsistent_echo(left, right):
    args, footer = _window(left, right)
    assert log_pages._time_bounds(args, footer.replace(left, "other"), True) is None
    assert log_pages._time_bounds(args, footer + "\n" + _CLOCK, True) is None
    assert log_pages._time_bounds(args, footer + "\n" + footer, True) is None
    without = log_pages._time_bounds(args, footer.replace(_CLOCK, ""), True)
    if _ANCHOR in (left, right):
        assert without[:2] == (_T - 90 * NS, _T - 30 * NS)
    else:
        assert without is None


@pytest.mark.parametrize(
    "left,right",
    [
        ("-30", "0"),
        ("-0", "-60"),
        ("-30", "-86401"),
        ("-86401", _ANCHOR),
        ("-30", "null"),
        ("-60", _ANCHOR.replace("Z", ".123Z")),
        ("-90", True),
        (-30, -60),
        ("-1", "1970-01-01T00:00:01Z"),
        ("-60", "2027-02-03T03:04:50-00:00"),
    ],
)
def test_unverified_precision_types_or_dates_never_support_a_citation(left, right):
    args, footer = _window(left, right)
    assert not log_pages.visible_times(args, footer, [_T - 40 * NS])
    assert log_pages._time_bounds(args, footer, True) is None


def test_compute_lower_bound_before_clipping_a_future_end():
    args, footer = _window("-60", "2027-02-03T03:05:50Z")
    assert log_pages._time_bounds(args, footer, True) is None
    assert log_pages._time_bounds(args, footer, False) == (_T - 30 * NS, _T, 60 * NS)
    assert log_pages.visible_times(
        args, footer, [_T - 50 * NS, _T - 30 * NS, _T, _T + 1]
    ) == {_T - 30 * NS, _T}
    args, footer = _window("-15", "2027-02-03T03:05:50Z")
    assert log_pages._time_bounds(args, footer, False) is None
    args, footer = _window("-30", "2027-02-03T03:05:50Z")
    assert log_pages._time_bounds(args, footer, False) is None


@pytest.mark.parametrize(
    "start,end,expected",
    [
        ("-60", "-30", True),
        ("-30", "-60", True),
        ("-60", _ANCHOR, True),
        (_ANCHOR, "-60", True),
        ("2027-02-03T03:03:20Z", "-30", False),
        ("-10", _ANCHOR, False),
    ],
)
def test_clock_index_uses_the_actual_interval_for_checkout_and_frontend(
    start, end, expected
):
    args, footer = _window(start, end)
    line = {**logs()[ORDER][0], "timestamp": stamp(70)}
    params, text = page(
        json.dumps(line),
        pod_name="checkoutservice-extra",
        start_time=start,
        end_time=end,
    )
    text = text.replace("- Pod:", footer + "\n- Pod:")
    raw = example(extra=[(params, text)], order="checkoutservice 03:04:05.070")
    before = deepcopy(raw)
    note = inspect(raw)
    assert (
        note
        and any(
            x["call"] == 4 and x["line"] == 1
            for c in note["citations"]
            for x in c["matches"]
        )
        is expected
    )
    assert raw == before
    event = json.dumps({"timestamp": stamp(70), "message": "request complete"})
    assert log_pages._frontend_scope(event, args, footer) is expected

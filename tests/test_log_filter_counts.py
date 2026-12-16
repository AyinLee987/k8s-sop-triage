"""Exercise retained aggregates independently of the pinned upstream replay."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_log_stages import ARGS, POD

from triage import log_filter_counts as counts

LIMITS = (100, 200)
PARAMS = {**ARGS, "filter": "error|FAIL", "exclude_filter": "retry", "limit": 1}


def _row(t, text):
    return SimpleNamespace(timestamp_ms=t, content=text)


def fixture():
    rows = [
        _row(None, "ERROR retry"),
        _row(0, "private"),
        _row(99, "fail"),
        _row(100, "error"),
        _row(150, "Retry"),
        _row(160, "error retry"),
        _row(200, "FAIL"),
        _row(201, "private error"),
    ]
    return rows, ([rows[-2]], 2, False, False, 2, 2)


def test_counts_are_before_display_cap_and_bypass_is_not_a_window_match():
    logs, result = fixture()
    before = deepcopy((logs, result, PARAMS))
    out = counts.observe(logs, PARAMS, LIMITS, result)
    assert (logs, result, PARAMS) == before
    assert out["total"] == 8 and out["matched"] == 6 and out["excluded"] == 2
    assert [o["clear"] for o in out["options"]] == [
        [],
        ["filter"],
        ["exclude_filter"],
        ["filter", "exclude_filter"],
    ]
    assert [(o["eligible"], o["inside"], o["outside"], o["bypassed"], o["shown"]) for o in out["options"]] == [
        (2, 2, 2, 0, 1),
        (3, 2, 2, 1, 1),
        (4, 3, 2, 1, 1),
        (6, 4, 2, 2, 1),
    ]
    assert all(o["unbounded"] == 0 for o in out["options"])
    for term in ("private", "error", "retry", "FAIL", POD, "-60", "timestamp_ms"):
        assert term not in json.dumps(out)


@pytest.mark.parametrize("field", ["filter", "exclude_filter"])
@pytest.mark.parametrize("value", [".*", "fail?", "a[b", "a||b", "a" * 65, "(a+)+", "|".join(["a"] * 17)])
def test_no_opaque_patterns_enter_regular_expression_engine(monkeypatch, field, value):
    logs, result = fixture()
    original = counts.re.compile

    def safe(pattern, *args, **kwargs):
        assert pattern != value
        return original(pattern, *args, **kwargs)

    monkeypatch.setattr(counts.re, "compile", safe)
    assert counts.observe(logs, {**PARAMS, field: value}, LIMITS, result) is None


@pytest.mark.parametrize("key,wrong", [(0, []), (1, 3), (1, False), (2, True), (3, True), (4, 0), (5, 0)])
def test_original_filter_outcome_must_match(key, wrong):
    logs, result = fixture()
    other = list(result)
    other[key] = wrong
    assert counts.observe(logs, PARAMS, LIMITS, tuple(other)) is None


def test_last_shown_rows_are_same_original_objects_in_order():
    logs, result = fixture()
    for shown in ([logs[3]], deepcopy(result[0])):
        assert counts.observe(logs, PARAMS, LIMITS, (shown, *result[1:])) is None
    params = {**PARAMS, "limit": 2}
    assert counts.observe(logs, params, LIMITS, ([logs[3], logs[6]], *result[1:]))
    assert counts.observe(logs, params, LIMITS, ([logs[6], logs[3]], *result[1:])) is None


@pytest.mark.parametrize("window", [None, (1,), (200, 100), (True, 200), (100, 200.0)])
def test_do_not_reconstruct_a_clock_from_request_or_current_time(window):
    logs, result = fixture()
    assert counts.observe(logs, PARAMS, window, result) is None


def test_unbounded_does_not_claim_a_timed_observation():
    logs = [_row(None, "x"), _row(50, "y")]
    output = counts.observe(
        logs,
        {**ARGS, "start_time": None, "filter": None, "exclude_filter": None},
        None,
        (logs, 2, False, False, 0, 0),
    )
    assert output["options"] == [
        {"clear": [], "eligible": 2, "shown": 2, "inside": 0, "outside": 0, "bypassed": 0, "unbounded": 2}
    ]

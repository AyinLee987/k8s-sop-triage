"""A named time can disqualify a unique batch but cannot select one or authorize a repair."""

import json
from copy import deepcopy

import pytest
from test_cart_burst import _group
from test_cart_reply_guards import _page
from test_decision_qualification import _pending
from test_decision_scope import _scenario
from test_latency_counts import CART, note, preview, source

from triage import (
    decision_drift,
    decision_scope,
    decision_text,
    frontend_failures,
    symptom_scope,
    trajectory,
)


def pending(clock, *pages):
    history, report = _scenario(False, *pages)
    if clock:
        report["root_causes"][1]["explains"] = (
            f"仅说明 {clock} 的 4 个 /cart 500（在用户 150 秒监控窗口之外）；对延迟贡献为 0"
        )
    answer = _pending(report, True)
    old = deepcopy((history, answer))
    check = decision_scope.review(history, answer)
    proposed = decision_text.preview(history, answer, prompt=history[0]["content"])
    events = decision_drift.locate([*history, answer], compacted=False)["first"]
    assert (history, answer) == old
    if clock:
        assert clock not in json.dumps([check, events])
    return bool(check), bool(proposed), any(e["kind"] == "scope_conflict" for e in events)


@pytest.mark.parametrize(
    ("clock", "expected"),
    [
        (None, True),
        ("14:01:00", True),
        ("12:01:10", False),
        ("14:01:01", False),
        ("14:00:59", False),
        ("14:01:00.7", False),
        ("14:01", False),
        ("14:01:60", False),
    ],
)
def test_before_submission_clock_agrees_with_original_completion_second(clock, expected):
    assert pending(clock) == (expected,) * 3


@pytest.mark.parametrize("clock", ["00:00:00", "12:30:04", "00:00:01", "23:59:59"])
def test_offline_scope_detail_and_replacement_use_same_second(clock):
    raw = source(CART.replace("00:00:00", clock), False)
    old = deepcopy(raw)
    t = trajectory.review(raw)
    fact = frontend_failures.evidence(raw, t["events"])
    scope = symptom_scope.inspect(raw, t, fact)
    assert scope["measurement"]["slow"] == 14 and len(fact) == 1
    assert clock not in json.dumps(scope)
    ok = clock == "00:00:00"
    assert bool(scope["separate"]) == bool(note(raw)) == bool(preview(raw)) == ok
    assert raw == old


def test_close_completions_crossing_a_second_are_not_all_in_the_named_second():
    rows = _group(3, 3, 4, 5)
    # At most 2 ms from the first completion to the last. The last pair
    # completes just after the second boundary, unlike the first two.
    times = ("00.998", "00.999", "00.998", "00.999", "00.999", "01.000", "01.000", "01.001")
    for row, value in zip(rows, times, strict=True):
        row["timestamp"] = "2026-01-02T14:01:" + value + "Z"
    page = _page(*rows)
    assert pending(None, page) == (True,) * 3
    for clock in ("14:01:00", "14:01:01"):
        assert pending(clock, page) == (False,) * 3


def test_matching_second_cannot_resolve_competing_batches():
    first = _group(3, 3, 4, 5)
    other = _group(3, 3, 4, 5, start=50)
    for row in other:
        row["timestamp"] = row["timestamp"].replace("14:01:00", "14:01:01")
    assert pending("14:01:00", _page(*first), _page(*other)) == (False,) * 3


@pytest.mark.parametrize("zone", ["Z", "+00:00", "+08:00", "-00:00", ""])
def test_utc_from_source_not_wall_clock_display_or_query_footer(zone):
    rows = _group(3, 3, 4, 5)
    for row in rows:
        prefix = "22:01:00" if zone == "+08:00" else "14:01:00"
        row["timestamp"] = row["timestamp"][:-1].replace("14:01:00", prefix) + zone
    assert pending("14:01:00", _page(*rows)) == (zone in ("Z", "+00:00", "+08:00"),) * 3


def test_all_original_stamps_must_fall_in_one_absolute_second():
    check = symptom_scope._completion_second
    assert check("00:00:00", [0, 999_999_999], 2)
    assert not check("00:00:00", [0, 1_000_000_000], 2)
    assert not check("00:00:00", [0, 86400_000_000_000], 2)
    assert not check("00:00:00", [0], 2)
    assert not check("00:00:00", [None, 0], 2)
    assert not check("00:00:00 或 00:00:00", [0, 0], 2)

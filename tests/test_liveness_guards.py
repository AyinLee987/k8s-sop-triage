"""Single-path checks for the frozen liveness windows, using only synthetic snapshots."""

from dataclasses import replace

import pytest

from scripts.liveness_windows import analyze, fixture


def assert_invalid(frames):
    result = analyze(frames)
    assert result.state == "invalid"
    assert result.reason


@pytest.mark.parametrize(
    ("samples", "expected"),
    [
        ([100, 100, 100], "none"),
        ([100, 100, 101, 101], "minority"),
        ([100, 101, 101], "majority"),
        ([101, 101, 101], "all"),
    ],
)
def test_inclusive_bucket_and_strict_majority(samples, expected):
    assert analyze(fixture(samples)).state == expected


def test_equal_window_sums_do_not_imply_equal_profiles():
    for samples, state in (([200, 200, 200], "all"), ([2, 2, 596], "minority")):
        frames = tuple(replace(f, failed=None, unknown=None) for f in fixture(samples))
        assert analyze(frames).state == state


@pytest.mark.parametrize("field", ["uid", "cid", "epoch", "restarts"])
def test_matching_outer_frames_do_not_hide_an_identity_change(field):
    start, middle, end = fixture([200] * 3)
    old = getattr(middle, field)
    other = old + 1 if isinstance(old, (int, float)) else f"{old}-new"
    assert_invalid((start, replace(middle, **{field: other}), end))


def test_incomplete_baseline_with_absent_results_is_not_healthy():
    start, middle, end = (
        replace(f, failed=None, unknown=None) for f in fixture([2] * 3)
    )
    assert_invalid((replace(start, complete=False), middle, end))


def test_historical_failures_may_remain_constant_but_not_disappear():
    frames = tuple(replace(f, failed=2) for f in fixture([2] * 3))
    assert analyze(frames).state == "none"
    assert_invalid((*frames[:2], replace(frames[2], failed=None)))


def test_first_failure_has_no_duration_entry():
    start, middle, end = (replace(f, failed=None) for f in fixture([2] * 3))
    assert_invalid((start, middle, replace(end, failed=1)))


def test_unknown_even_when_histogram_matches_success_plus_unknown():
    start, middle, end = (replace(f, unknown=None) for f in fixture([2] * 3))
    mixed = replace(
        end,
        unknown=1,
        count=end.count + 1,
        inf=end.inf + 1,
        le=end.le + 1,
        total=end.total + 0.002,
    )
    assert_invalid((start, middle, mixed))


def test_too_few_successes():
    assert_invalid(fixture([200, 200]))


def test_single_slow_baseline_probe_despite_clean_incident_window():
    start, middle, end = fixture([2] * 3)
    # Replace a baseline 2 ms observation with 200 ms in both cumulative frames.
    updated = [replace(f, total=f.total + 0.198, le=f.le - 1) for f in (middle, end)]
    assert_invalid((start, *updated))


@pytest.mark.parametrize("field", ["success", "inf"])
def test_result_or_infinite_bucket_disagrees_with_count(field):
    start, middle, end = fixture([200] * 3)
    assert_invalid((start, middle, replace(end, **{field: getattr(end, field) + 1})))


def test_small_bucket_reset_even_though_total_count_increases():
    start, middle, end = fixture([200] * 3)
    assert_invalid((start, middle, replace(end, le=middle.le - 1)))


@pytest.mark.parametrize(("sample_ms", "sum_s"), [(2, 0.32), (200, 0.28)])
def test_window_sum_impossible_given_bucket_delta(sample_ms, sum_s):
    start, middle, end = fixture([sample_ms] * 3)
    assert_invalid((start, middle, replace(end, total=middle.total + sum_s)))

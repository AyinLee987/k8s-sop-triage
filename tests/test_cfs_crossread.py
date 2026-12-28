"""Synthetic checks for endpoint uncertainty, counter validity and classification."""

import json
from copy import deepcopy

import pytest

from scripts.cfs_crossread import check_member

START = 1_700_000_000_000
END = START + 30_000


def _sample(hits=25, periods=50):
    row = {
        "status": "ok",
        "first": [START, 10, 100],
        "last": [END, 10 + hits, 100 + periods],
        "counts": [hits, periods],
    }
    log = [
        [t + delta, h, p]
        for t, h, p in (row["first"], row["last"])
        for delta in (-250, 250)
    ]
    return row, log


@pytest.mark.parametrize(
    ("hits", "periods", "expected"),
    [
        (25, 50, "high"),
        (49, 100, "unknown"),
        (5, 100, "low"),
        (6, 100, "unknown"),
        (49, 49, "unknown"),
        (0, 49, "unknown"),
        (0, 50, "low"),
        (50, 50, "high"),
    ],
)
def test_classify_only_verified_window(hits, periods, expected):
    assert check_member(*_sample(hits, periods))["state"] == expected


def test_select_nearest_outside_guard_and_preserve_inputs():
    row, _ = _sample()
    log = [
        [START - 2100, 8, 98],
        [START - 250, 9, 99],
        [START - 249, 11, 101],
        [START + 250, 12, 102],
        [END - 250, 34, 149],
        [END + 249, 34, 149],
        [END + 250, 36, 151],
        [END + 2100, 37, 152],
    ]
    before = deepcopy((row, log))
    verified = check_member(row, log)
    assert verified["state"] == "high"
    assert json.loads(json.dumps(verified))["bounds"] == {
        "first": [log[1], log[3]],
        "last": [log[4], log[6]],
    }
    assert before == (row, log)


@pytest.mark.parametrize("index", range(4))
@pytest.mark.parametrize(
    ("distance", "state"), [(2000, "high"), (2001, "unknown"), (249, "unknown")]
)
def test_each_side_required_in_range(index, distance, state):
    row, log = _sample()
    log[index][0] += (distance - 250) * (1 if index % 2 else -1)
    assert check_member(row, log)["state"] == state


@pytest.mark.parametrize("index", range(4))
@pytest.mark.parametrize("column", [1, 2])
def test_disagreement_at_either_endpoint(index, column):
    row, log = _sample()
    # Shift a whole pair together so that the process log itself is valid.
    start = index // 2 * 2
    for point in log[start : start + 2]:
        point[column] += 1 if index % 2 == 0 else -1
    result = check_member(row, log)
    assert result["state"] == "unknown"
    assert result["reason"] == (
        "first_incompatible" if start == 0 else "last_incompatible"
    )


@pytest.mark.parametrize("log", [None, [], [None], [[START, 1]], [[START, True, 100]]])
def test_unusable_log(log):
    assert check_member(_sample()[0], log)["state"] == "unknown"


@pytest.mark.parametrize(
    "middle",
    [
        [START + 250, 11, 102],  # duplicate timestamp
        [START, 10, 100],  # log out of order
        [START + 500, 9, 102],  # hits reset
        [START + 500, 10, 99],  # period reset
        [START + 500, 12, 101],  # more throttled periods than elapsed periods
        [START + 500, 10.0, 100],
    ],
)
def test_never_sort_or_discard_suspicious_process_points(middle):
    row, log = _sample()
    log.insert(2, middle)
    assert check_member(row, log)["state"] == "unknown"


@pytest.mark.parametrize(
    "change",
    [
        {"status": "identity_changed"},
        {"counts": [24, 50]},
        {"counts": [25, 50.0]},
        {"first": [START, -1, 100]},
        {"last": [START, 35, 150]},
        {"last": [END, 61, 150], "counts": [51, 50]},
    ],
)
def test_bad_member(change):
    row, log = _sample()
    assert check_member(row | change, log)["state"] == "unknown"
    assert check_member({"status": "no_periods"}, log)["state"] == "unknown"

"""Independent ledger and ambiguity checks for matched catalog traces."""

from collections import Counter
from copy import deepcopy

import pytest

from experiments.business import catalog_boundary_worker as worker
from scripts import catalog_boundary as check


@pytest.fixture
def archive():
    return check.read(check.LEDGER)


@pytest.mark.parametrize(
    "ns,want",
    [
        (0, "S"),
        (40_000_000, "S"),
        (40_000_001, "?"),
        (79_999_999, "?"),
        (80_000_000, "L"),
        (-1, "?"),
        (True, "?"),
        (None, "?"),
    ],
)
def test_thresholds(ns, want):
    assert check.band(ns) == want


def test_six_orders_balanced_with_extra_warmup():
    warm, *groups = worker.schedule()
    assert warm == check.METHODS
    assert len(groups) == len(set(groups)) == 6
    for position in zip(*groups, strict=True):
        assert Counter(position) == {key: 2 for key in check.METHODS}


@pytest.mark.parametrize("mode", check.MODES)
def test_checks_never_wait_and_business_matches_the_plan(mode):
    for method in check.METHODS:
        pause = worker.pause_ms(mode, method)
        delayed = check.expected(mode, method)[1] == "L"
        assert pause == ((102 if mode == "split" else 205) if delayed else 0)


def test_recompute(archive):
    result = check.evaluate(archive)
    assert result["same_histograms"]
    t = result["totals"]
    assert t["tcp"] == t["check"] == t["tcp_short"] == t["check_short"] == 36
    assert t["business"] == 72
    assert t["matched"] == t["agreed"] == t["correct"] == t["marker_agrees"] == 72
    assert t["over_180"] == 42 and not (t["unlinked"] or t["wrong"] or t["undecided"])
    assert t["foreign"] == 6
    groups = result["groups"]
    for label, want in [("relay", "SL"), ("internal", "LS"), ("split", "LL")]:
        group = groups[label]
        assert group["bands"]["segments"] == {want: 12}
        assert all(group["bands"][m] == {"L": 6} for m in check.METHODS[1:])
    assert groups["detail"]["bands"]["GetProduct"] == {"L": 6}
    assert groups["detail"]["bands"]["ListProducts"] == {"S": 6}
    assert groups["detail"]["bands"]["segments"] == {"SS": 6, "SL": 6}


@pytest.mark.parametrize(
    "change",
    [
        {"id": 0},
        {"parent": 0},
        {"duration": -1},
        {"duration": 1_000_000_000},
        {"valid": False},
    ],
)
def test_unlinked_is_not_quick(archive, change):
    record = archive["groups"][1]["rows"][4]
    record["spans"][0].update(change)
    stats = check.evaluate(archive)["totals"]
    assert stats["business"] == 72 and stats["unlinked"] == stats["undecided"] == 1
    assert stats["matched"] == stats["correct"] == 71 and not stats["wrong"]


@pytest.mark.parametrize("length", [0, 2])
def test_gap_or_duplicate_never_counts_twice(archive, length):
    row = archive["groups"][1]["rows"][4]
    row["spans"] *= length
    stats = check.evaluate(archive)["totals"]
    assert stats["unlinked"] == 1 and stats["business"] == 72


def test_overlapping_span_ids_discard_both(archive):
    first, second = archive["groups"][1]["rows"][4:6]
    first["spans"][0]["id"] = second["spans"][0]["id"]
    assert check.evaluate(archive)["totals"]["unlinked"] == 2


def test_timing_estimate_not_derived_from_injection_or_markers(archive):
    row = archive["groups"][1]["rows"][4]
    row["spans"][0]["duration"] = 1_000
    stats = check.evaluate(archive)["totals"]
    assert stats["marker_agrees"] == 72
    assert stats["wrong"] == 1 and stats["agreed"] == stats["correct"] == 71
    row["spans"][0]["duration"] = 60_000_000
    stats = check.evaluate(archive)["totals"]
    assert not stats["wrong"] and stats["undecided"] == 1


def test_bad_relay_reference_does_not_overwrite_otel_estimate(archive):
    row = archive["groups"][2]["rows"][4]
    row["post"] = 0
    stats = check.evaluate(archive)["totals"]
    assert stats["marker_agrees"] == stats["agreed"] == 71
    assert stats["correct"] == 72


@pytest.mark.parametrize(
    "updates",
    [
        {"group": 0},
        {"i": True},
        {"upstream": 0},
        {"post": -1},
        {"elapsed": 1},
        {"ok": 1},
        {"method": "other"},
        {"spans": {}},
        {"extra": 0},
    ],
)
def test_invalid_rows_are_not_dropped(archive, updates):
    archive["groups"][1]["rows"][4].update(updates)
    with pytest.raises(ValueError):
        check.evaluate(archive)


def test_no_missing_case_or_duplicate(archive):
    data = deepcopy(archive)
    data["groups"][5] = data["groups"][0]
    with pytest.raises(ValueError):
        check.evaluate(data)
    archive["groups"][0]["rows"].pop()
    with pytest.raises(ValueError):
        check.evaluate(archive)

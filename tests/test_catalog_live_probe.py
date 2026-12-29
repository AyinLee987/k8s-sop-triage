"""R142 uses synthetic pages only. No kubelet or timestamps are needed."""

import json

import pytest

from scripts.catalog_live_probe import compare, read
from scripts.liveness_projection import project

TARGET = {
    "namespace": "trial",
    "pod": "catalog-a",
    "container": "server",
    "uid": "pod-a",
}
LABELS = 'namespace="trial",pod="catalog-a",container="server",probe_type="Liveness"'
MARKER = "process_start_time_seconds 1.70000000025e+09"
HIST = "prober_probe_duration_seconds"


def page(n=20, slow=2, *, failed=None, unknown=None):
    values = [MARKER, "# TYPE process_start_time_seconds gauge"]
    for key, value in (
        ("successful", n - (unknown or 0)),
        ("failed", failed),
        ("unknown", unknown),
    ):
        if value is not None:
            values.append(
                f'prober_probe_total{{{LABELS},pod_uid="pod-a",result="{key}"}} {value}'
            )
    # Fast samples sit exactly in the 100 ms bucket. Slow samples are 200 ms.
    values += [
        f'{HIST}_bucket{{le="0.1",{LABELS}}} {n - slow}',
        f'{HIST}_bucket{{{LABELS},le="+Inf"}} {n}',
        f"{HIST}_sum{{{LABELS}}} {(n + slow) / 10}",
        f"{HIST}_count{{{LABELS}}} {n}",
    ]
    return "\n".join(values)


def sample(*args, **kwargs):
    return read(page(*args, **kwargs), **TARGET)


def test_default_projection_and_bound_page_with_unrelated_series():
    other = page(30).split("\n", 1)[1].replace("trial", "boutique")
    target = {k: v for k, v in TARGET.items() if k != "namespace"}
    assert project(other, **target)["count"] == 30
    combined = page() + "\n" + other
    assert project(combined, **TARGET)["count"] == 20
    expected = sample()
    assert expected["epoch"] == "1700000000.25"
    assert read(combined, **TARGET) == expected
    assert json.loads(json.dumps(expected, allow_nan=False)) == expected


@pytest.mark.parametrize(
    "marker",
    [
        "",
        MARKER + "\n" + MARKER,
        MARKER + '\nprocess_start_time_seconds{node="a"} 100',
        MARKER + " 123",
        "process_start_time_seconds NaN",
        "process_start_time_seconds +Inf",
        "process_start_time_seconds 0",
        "process_start_time_seconds 1_000",
        "process_start_time_seconds 1e999",
        "process_start_time_seconds 1e-999",
    ],
)
def test_requires_one_finite_positive_marker_on_that_page(marker):
    with pytest.raises(ValueError):
        read(page().replace(MARKER, marker), **TARGET)


@pytest.mark.parametrize(
    ("original", "changed"),
    [
        ("Liveness", "Readiness"),
        ("trial", "boutique"),
        ("catalog-a", "catalog-b"),
        ("server", "other"),
        ("pod-a", "pod-b"),
        ('le="0.1"', 'le="0.2"'),
        ('le="+Inf"', 'le="1"'),
        ('result="successful"', 'result="failed"'),
        ("_sum{", "_other{"),
        ("_count{", "_other{"),
        ("} 18\n", "} 21\n"),
        ("} 2.2\n", "} 0.2\n"),
        ('"successful"} 20', '"successful"} 19'),
    ],
)
def test_missing_foreign_or_inconsistent_target_is_unusable(original, changed):
    with pytest.raises(ValueError):
        read(page().replace(original, changed), **TARGET)


def test_duplicate_or_stale_uid_cannot_supply_a_missing_series():
    stale = page(failed=1).splitlines()[3].replace("pod-a", "old-uid")
    for duplicate in [stale, page().splitlines()[-1]]:
        with pytest.raises(ValueError):
            read(page() + "\n" + duplicate, **TARGET)


@pytest.mark.parametrize(
    ("n", "slow", "decision"),
    [
        (4, 0, "fast"),
        (5, 1, "fast"),
        (4, 1, "undetermined"),
        (5, 4, "slow"),
        (4, 4, "slow"),
    ],
)
def test_classifies_interval_counts_only(n, slow, decision):
    result = compare(sample(), sample(20 + n, 2 + slow))
    assert result["valid"] and result["decision"] == decision
    assert result["count"] == result["success"] == result["inf"] == n
    assert result["slow"] == slow and result["le"] == n - slow
    assert not result["reason"]
    assert json.loads(json.dumps(result, allow_nan=False)) == result


@pytest.mark.parametrize(
    ("end", "reason"),
    [
        (sample(23), "short"),
        (sample(25, failed=1), "failed"),
        (sample(25, unknown=1), "unknown"),
        (sample(18), "counter_reset"),
        (sample(24, 7), "counter_reset"),
        (sample(24, 1), "unbalanced"),
        ({**sample(24), "total": 2.1}, "invalid_sum"),
        ({**sample(24), "total": 2.7}, "sum_too_high"),
        ({**sample(24, 6), "total": 2.5}, "sum_too_low_or_ambiguous"),
    ],
)
def test_refuse_short_failed_unknown_or_incoherent_intervals(end, reason):
    result = compare(sample(), end)
    assert result["reason"] == reason
    assert not result["valid"] and result["decision"] == "undetermined"


def test_previous_end_checks_continuity_without_diluting_the_current_window():
    previous = sample(10, 2)
    start, end = sample(20, 2), sample(25, 7)
    assert compare(start, end, previous=previous)["decision"] == "slow"
    assert compare(start, end, previous=start)["valid"]
    for previous in (sample(21), sample(19, 3), sample(19, 0), sample(20, failed=1)):
        assert not compare(start, end, previous=previous)["valid"]


def test_historical_results_must_not_disappear_or_be_counted_again():
    start = sample(failed=1, unknown=2)
    end = sample(24, failed=1, unknown=2)
    assert compare(start, end)["valid"]
    assert not compare(start, sample(24, unknown=2))["valid"]
    assert not compare(start, sample(24, failed=1))["valid"]


@pytest.mark.parametrize("key", [*TARGET, "epoch"])
def test_identity_change_during_gap_or_window(key):
    start, end = sample(), sample(24)
    changed = "1700000000.25000001" if key == "epoch" else "other"
    assert not compare(start, {**end, key: changed})["valid"]
    assert not compare(start, end, previous={**start, key: changed})["valid"]


def test_equivalent_epoch_spellings_and_untrusted_snapshot_fields():
    end = read(page(24).replace("1.70000000025e+09", "1700000000.250"), **TARGET)
    assert compare(sample(), end)["valid"]
    for bad in (None, {}, {**end, "le": True}, {**end, "total": float("nan")}):
        assert not compare(sample(), bad)["valid"]

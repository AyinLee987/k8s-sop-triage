"""Synthetic kubelet text pages. No client, cluster or sample archive required."""

from dataclasses import replace
from decimal import Decimal

import pytest

from scripts.liveness_projection import epoch, parse, project
from scripts.liveness_windows import analyze, fixture

TARGET = {"pod": "cart", "container": "server", "uid": "cart-1"}
LABELS = 'probe_type="Liveness",namespace="boutique",container="server",pod="cart"'
DURATION = "prober_probe_duration_seconds"
SUCCESS = (
    'prober_probe_total{result="successful",pod_uid="cart-1",' + LABELS + "} 6.06e2"
)
HISTOGRAM = (
    f'{DURATION}_bucket{{le="0.05",{LABELS}}} 603',
    f'{DURATION}_bucket{{{LABELS},le="0.1"}} 603',
    f'{DURATION}_bucket{{{LABELS},le="+Inf"}} 606',
    f"{DURATION}_sum{{{LABELS}}} 1.806e+00",
    f"{DURATION}_count{{{LABELS}}} 606",
)
PAGE = "\n".join((f"# TYPE {DURATION} histogram", SUCCESS, *HISTOGRAM))


def test_parse_exact_decimal_and_unordered_labels():
    name, labels, value = parse(HISTOGRAM[3])
    assert name == "prober_probe_duration_seconds_sum"
    assert labels == {
        "probe_type": "Liveness",
        "container": "server",
        "pod": "cart",
        "namespace": "boutique",
    }
    assert value == Decimal("1.806")


@pytest.mark.parametrize(
    "bad",
    [
        SUCCESS.replace('pod="cart"', 'pod="cart",pod="cart"'),
        SUCCESS.replace('namespace="boutique",', ""),
        SUCCESS.replace('pod="cart"', 'pod="cart",'),
        SUCCESS.replace('pod="cart"', 'pod=""'),
        SUCCESS.replace("6.06e2", "NaN"),
        SUCCESS.replace("6.06e2", "606 1000"),
    ],
)
def test_invalid_sample_is_not_repaired(bad):
    with pytest.raises(ValueError):
        parse(bad)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Liveness", "Readiness"),
        ("boutique", "boutique-other"),
        ('pod="cart"', 'pod="cart-2"'),
        ('container="server"', 'container="server-2"'),
    ],
)
def test_other_series_cannot_contribute_to_selected_target(before, after):
    foreign = PAGE.replace(before, after).replace("cart-1", "foreign-uid")
    assert project(foreign + "\n" + PAGE, **TARGET) == {
        "success": 606,
        "failed": None,
        "unknown": None,
        "total": 1.806,
        "count": 606,
        "le": 603,
        "inf": 606,
    }
    # A complete unrelated histogram cannot supply a missing target bucket.
    with pytest.raises(ValueError):
        project(foreign + "\n" + PAGE.replace(HISTOGRAM[1], ""), **TARGET)


@pytest.mark.parametrize(
    "bad_page",
    [
        PAGE.replace('pod_uid="cart-1",', ""),
        PAGE.replace('result="successful"', 'result="success"'),
        PAGE + "\n" + SUCCESS.replace("cart-1", "old-uid"),
        PAGE + "\n" + HISTOGRAM[2],
        PAGE + "\n" + HISTOGRAM[1].replace('"0.1"', '"0.10"'),
        PAGE.replace("_sum{", '_sum{pod_uid="cart-1",'),
        PAGE.replace("_count{", '_count{result="successful",'),
        PAGE.replace("6.06e2", "606.00000000000001"),
        PAGE.replace("6.06e2", "9007199254740992"),
    ],
)
def test_ambiguous_or_invalid_target_is_rejected(bad_page):
    with pytest.raises(ValueError):
        project(bad_page, **TARGET)


def test_projected_failure_is_reported_even_with_an_intact_histogram():
    failure = SUCCESS.replace("successful", "failed").replace("6.06e2", "1")
    a, b, c = fixture([200] * 3)
    values = project(PAGE + "\n" + failure, **TARGET)
    result = analyze((a, b, replace(c, **values)))
    assert (result.state, result.reason, result.failures) == ("invalid", "failed", 1)


START = "process_start_time_seconds 1.70000000025e+09"


def test_kubelet_restart_invalidates_otherwise_consistent_windows():
    first = epoch("# TYPE process_start_time_seconds gauge\n" + START)
    second = epoch("process_start_time_seconds 1700000000.5")
    assert (first, second) == (1700000000.25, 1700000000.5)
    frames = tuple(replace(f, epoch=str(first)) for f in fixture([200] * 3))
    assert analyze(frames).state == "all"
    a, b, c = frames
    result = analyze((a, b, replace(c, epoch=str(second))))
    assert (result.state, result.reason) == ("invalid", "identity_changed")


@pytest.mark.parametrize(
    "page",
    [
        "other_process_start_time_seconds 123",
        START + "\n" + START,
        "process_start_time_seconds NaN",
        "process_start_time_seconds +Inf",
        "process_start_time_seconds 0",
        START + " 123456",
    ],
)
def test_missing_duplicated_or_invalid_kubelet_epoch(page):
    with pytest.raises(ValueError):
        epoch(page)

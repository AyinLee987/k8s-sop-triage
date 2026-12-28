"""Synthetic, offline controls for R51. No kubelet client or snapshot files."""

import json
from dataclasses import replace

import pytest

from scripts.cart_liveness_probes import assess, project
from scripts.liveness_windows import Frame


def sample(container, ns="trial", pod="pair", uid="uid", kind="Liveness", n=3):
    labels = f'container="{container}",namespace="{ns}",pod="{pod}",probe_type="{kind}"'
    name = "prober_probe_duration_seconds"
    return (
        f'prober_probe_total{{{labels},pod_uid="{uid}",result="successful"}} {n}\n'
        f'{name}_bucket{{{labels},le="0.1"}} {n}\n'
        f'{name}_bucket{{{labels},le="+Inf"}} {n}\n'
        f"{name}_sum{{{labels}}} {n / 1000}\n"
        f"{name}_count{{{labels}}} {n}\n"
    )


def test_only_the_exact_namespace_pod_and_liveness():
    page = (
        sample("server", ns="boutique", n=22)
        + sample("server", ns="trial-extra", n=10)
        + sample("redis", pod="other", n=17)
        + sample("redis", kind="Readiness", n=13)
        + sample("sidecar", n=9)
        + sample("redis", n=6)
        + sample("server")
    )
    result = project(page, "trial", "pair", "uid")
    assert result["cart"] == {
        "success": 3,
        "failed": None,
        "unknown": None,
        "count": 3,
        "total": 0.003,
        "le": 3,
        "inf": 3,
    }
    assert result["redis"]["count"] == 6
    assert result["redis"]["total"] == 0.006


@pytest.mark.parametrize(
    "server",
    [
        sample("server", ns="boutique"),
        sample("server", uid="other"),
        sample("server") * 2,
        sample("server").replace(
            'namespace="trial"', 'namespace="trial",namespace="other"'
        ),
        sample("server").replace('le="0.1"', 'le="0.2"')
        + sample("server", ns="boutique"),
    ],
)
def test_no_cross_namespace_fallback_or_duplicate_labels(server):
    with pytest.raises(ValueError):
        project(server + sample("redis"), "trial", "pair", "uid")


def series(name="server", n=3):
    return [
        Frame(
            node="node",
            epoch="epoch",
            pod="pair",
            uid="uid",
            container=name,
            cid=name + "-id",
            restarts=0,
            at=at,
            success=n * i,
            failed=None,
            unknown=None,
            count=n * i,
            total=n * i / 1000,
            le=n * i,
            inf=n * i,
        )
        for i, at in enumerate((0, 60000, 100000, 160000, 200000, 260000))
    ]


def test_only_three_windows_per_lane_and_no_identity_in_result():
    cart = series()
    # Slow observations, failures and unknowns occur only in the gaps.
    for i, f in enumerate(cart):
        g = i // 2
        cart[i] = replace(
            f,
            total=f.total + 0.2 * g,
            le=f.le - g,
            failed=g,
            unknown=g,
            success=f.success - g,
        )
    report = assess(cart, series("redis", 6))
    assert report["supported"]
    assert len(report["windows"]) == 6
    for i, row in enumerate(report["windows"]):
        assert row["elapsed_ms"] == 60000
        assert row["interval"] == i // 2 + 1
        assert (
            row["observed"] == row["successes"] == (3 if row["route"] == "cart" else 6)
        )
        assert row["failures"] == row["unknowns"] == row["above_100ms"] == 0
        assert row["mean_ms"] == 1
    assert "server-id" not in json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("i", [1, 3, 5])
@pytest.mark.parametrize("lane", [0, 1])
def test_a_single_slow_success_vetoes_even_with_fast_mean(i, lane):
    lanes = [series(), series("redis")]
    for j in range(i, 6):
        f = lanes[lane][j]
        lanes[lane][j] = replace(f, le=f.le - 1, total=f.total + 0.12)
    report = assess(*lanes)
    assert not report["supported"]
    assert [r["interval"] for r in report["windows"] if r["above_100ms"]] == [
        i // 2 + 1
    ]
    assert all(r["mean_ms"] < 100 for r in report["windows"])


@pytest.mark.parametrize("reason", ["short", "failed", "unknown"])
def test_no_missing_or_unsuccessful_window_is_fast(reason):
    cart = series(n=0 if reason == "short" else 3)
    if reason == "failed":
        cart[-1] = replace(cart[-1], failed=1)
    elif reason == "unknown":
        cart[-1] = replace(cart[-1], unknown=1, success=14)
    report = assess(cart, series("redis"))
    assert not report["supported"]
    assert report["windows"][-2]["reason"] == reason
    assert len(report["windows"]) == 6
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize(
    "changes",
    [
        {"epoch": "other"},
        {"node": "other"},
        {"pod": "other"},
        {"uid": "other"},
        {"container": "server"},
        {"cid": "server-id"},
        {"at": 1},
        {"complete": False},
        {"inf": 100},
        {"total": float("nan")},
    ],
)
def test_reject_unpaired_or_invalid_readings(changes):
    with pytest.raises(ValueError):
        assess(series(), [replace(f, **changes) for f in series("redis")])


@pytest.mark.parametrize(
    "changes",
    [
        {"restarts": 1},
        {"cid": "new"},
        {"at": 60000},
        {"success": 2, "le": 2, "inf": 2, "count": 2, "total": 0.002},
    ],
)
def test_no_splicing_or_counter_reset_in_gap(changes):
    cart = series()
    redis = series("redis")
    cart[2] = replace(cart[2], **changes)
    if "at" in changes:
        redis[2] = replace(redis[2], **changes)
    with pytest.raises(ValueError):
        assess(cart, redis)


def test_incomplete_capture_is_not_a_shorter_trial():
    with pytest.raises(ValueError):
        assess(series()[:-1], series("redis")[:-1])

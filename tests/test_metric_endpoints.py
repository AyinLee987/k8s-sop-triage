"""Only synthetic cAdvisor lines and archived-format controls. No Kubernetes access."""

import json

import pytest
from test_cfs_review import BOUND, inspect, sample
from test_metric_windows import POD, A, B, parse, series
from test_trajectory_review import POD as CART
from test_trajectory_review import (
    assert_scope_check,
    metric,
    sidecar_log,
    sidecar_record,
)
from test_turn_replay import project

from scripts import pod_metrics
from triage import cfs_review

BASE = 1735732800123


def render(start=BASE, end=BASE + 10001, *, group="group", legacy=False):
    a = parse(series("shop", 3, 150, 10, start, group))
    b = parse(series("shop", 5, 160, 13, end, group))
    return pod_metrics.table([POD], a, b, 15, legacy_window=legacy)


def test_nominal_wait_is_distinct_from_actual_interval():
    old, new = render(legacy=True), render()
    assert new.splitlines()[:3] == old.splitlines()[:3]
    assert "窗口 = 最近约 15 秒。" in old and "窗口 = 最近约" not in new
    assert "采集等待合计约 15 秒" in new
    assert new.endswith("第 1 行  2025-01-01T12:00:00.123Z 至 2025-01-01T12:00:10.124Z")
    assert "group" not in new and "shop" not in new
    assert "1970-01-01T23:59:59.999Z 至 1970-01-02T00:00:00.001Z" in render(86399999, 86400001)


def test_pod_max_cannot_substitute_for_member_endpoints():
    out = pod_metrics.table([POD], parse(A), parse(B), 15)
    assert "13%（40/300）" in out and "端点不一致" in out and "1970-" not in out
    # Equal durations with different starts also lack common endpoints.
    other = B.replace("121000", "111000")
    assert "端点不一致" in pod_metrics.table([POD], parse(A), parse(other), 15)
    # Only contributors to the period denominator are dated.
    idle = series("logger", 3, 120, 30, 121000) + series("shop", 5, 250, 10, 110000)
    out = pod_metrics.table([POD], parse(A), parse(idle), 15)
    assert "0%（0/100）" in out and "00:01:40.000Z 至 1970-01-01T00:01:50.000Z" in out
    assert "端点不一致" not in out


@pytest.mark.parametrize("start,end,group", [(0, 10000, "x"), (1, 1, "x"), (1, 2**63 - 1, "x"), (2, 4, " ")])
def test_unsupported_or_unrepresentable_times_do_not_emit_intervals(start, end, group):
    assert "限流周期采样端点" not in render(start, end, group=group)


def test_aggregate_dict_has_no_identity():
    left = {POD["name"]: dict(parse(A)[POD["name"]])}
    right = {POD["name"]: dict(parse(B)[POD["name"]])}
    assert "限流周期采样端点" not in pod_metrics.table([POD], left, right, 15)


def test_row_mapping_includes_missing_and_unrecognized_pods_and_is_bounded():
    pods = [{**POD, "name": f"demo-{n:02d}"} for n in reversed(range(33))]

    def capture(stamp, total):
        lines = [
            series("shop", 2, total, 10, stamp).replace(POD["name"], p["name"])
            for p in pods
            if p["name"] in ("demo-01", "demo-31", "demo-32")
        ]
        return parse("".join(lines))

    out = pod_metrics.table(pods, capture(BASE, 10), capture(BASE + 1000, 11), 15)
    assert out.count("0%（0/1）") == 3
    assert "第 2、32 行" in out and out.count("2025-") == 2


def current(extra=""):
    return (
        "boutique_pod_metrics",
        {"window_seconds": 15},
        "命名空间 boutique 各 Pod 的资源指标\n\n" + render().replace(POD["name"], CART) + extra,
    )


@pytest.mark.parametrize("extra", ["", "\n窗口 = 最近约 15 秒。", "\n采集等待合计约 15 秒。各指标独立刷新，"])
def test_wait_never_proves_followup_coverage_or_exports_timestamps(extra):
    raw = sidecar_record(current(extra), sidecar_log())
    trace = assert_scope_check(raw)
    assert "2025-01" not in json.dumps(trace)
    e = trace["events"][0]
    assert e["requested_window_s"] == 15 and not e.get("window_s")
    assert e["pod_cpu"][0]["periods"] == 10
    assert "window_s" not in project(raw)[0]


def test_only_use_counts_to_locate_a_unique_current_calculation():
    note = inspect(sample(BOUND, current()))
    assert note["window_s"] == 15 and "正文引用了 15 秒" in cfs_review.observation(note)
    assert "15 秒窗口内" not in cfs_review.observation(note)
    assert inspect(sample(BOUND, current(), metric(3))) is None
    assert inspect(sample(BOUND, current(), metric(3, window=20))) is None
    name, args, body = current()
    twenty = (name, args, body.replace("12:00:10.124Z", "12:00:20.123Z"))
    actual = BOUND.replace("15 秒", "20 秒")
    assert inspect(sample(actual, twenty))["window_s"] == 20
    assert inspect(sample(actual, twenty, (name, args, body.replace("约 15", "约 20")))) is None
    assert inspect(sample(BOUND, current("\n窗口 = 最近约 15 秒。"))) is None
    assert inspect(sample(BOUND, current("\n采集等待合计约 15 秒。各指标独立刷新，"))) is None

"""Synthetic cAdvisor data only. No scenario files, credentials or live kubelets."""
import json
import sys
from types import SimpleNamespace

import pytest

from scripts import validate_injection as vi
from triage.kube import FakeRunner, KubeResult

POD = "orders-api-abc-a"
OTHER = "orders-api-abc-b"


def sample(ts, cpu, periods, hits):
    return {vi.USAGE: (cpu, ts), vi.PERIODS: (periods, ts), vi.THROTTLED: (hits, ts)}


def pair():
    return {POD: sample(1000, 10, 100, 10)}, {POD: sample(2000, 10.5, 110, 12)}


@pytest.mark.parametrize("suffix", ["", "/server"])
def test_sum_rates_and_weight_by_period_count_regardless_of_replica_order(suffix):
    a, b = POD + suffix, OTHER + suffix
    first = {a: sample(1000, 10, 100, 10), b: sample(3000, 30, 500, 0)}
    second = {a: sample(2000, 10.5, 110, 12), b: sample(6000, 30.75, 590, 0)}
    rows = vi.throttling(first, second, 60)
    assert rows == vi.throttling(first, dict(reversed(second.items())), 60)
    row = rows["orders-api" + suffix]
    assert row["cpu_m"] == 750 and row["throttled"] == "2/100"
    assert row["throttled_share"] == 0.02
    assert row["coverage"] == {"replicas": 2, "cpu": 2, "cfs": 2}
    assert not row["issues"]


def test_replaced_replicas_do_not_turn_lifetime_counts_into_window_counts():
    first, second = pair()
    first[OTHER] = sample(1000, 1, 10, 0)
    second["orders-api-new-c"] = sample(2000, 300, 5000, 4500)
    row = vi.throttling(first, second, 1)["orders-api"]
    assert row["cpu_m"] is row["throttled"] is row["throttled_share"] is None
    assert row["coverage"] == {"replicas": 3, "cpu": 1, "cfs": 1}
    assert row["issues"] == ["missing_baseline", "missing_followup"]


@pytest.mark.parametrize(("metric", "point", "issue"), [
    (vi.THROTTLED, None, "missing_metric"),
    (vi.PERIODS, (5, 2000), "counter_reset"),
    (vi.THROTTLED, (1, 2000), "counter_reset"),
    (vi.PERIODS, (110, 1000), "not_refreshed"),
    (vi.THROTTLED, (12, 900), "not_refreshed"),
    (vi.PERIODS, (110, 0), "missing_timestamp"),
    (vi.THROTTLED, (12, 2010), "window_mismatch"),
    (vi.THROTTLED, (21, 2000), "invalid_counts"),  # 11 throttled > 10 elapsed
    (vi.THROTTLED, (10.5, 2000), "invalid_counter"),
    (vi.THROTTLED, (float("nan"), 2000), "invalid_counter"),
    (vi.PERIODS, (float("inf"), 2000), "invalid_counter"),
])
def test_bad_period_evidence_never_looks_like_zero_throttling(metric, point, issue):
    first, second = pair()
    if point is None:
        first[POD].pop(metric)
    else:
        second[POD][metric] = point
    rows = vi.throttling(first, second, 300)
    row = rows["orders-api"]
    assert row["issues"] == [f"cfs_{issue}"]
    assert row["cpu_m"] == 500 and row["throttled_share"] is row["throttled"] is None
    assert "unavailable" in vi.format_throttling(rows)
    json.dumps(rows, allow_nan=False)


@pytest.mark.parametrize(("point", "issue"), [
    ((1, 2000), "counter_reset"), ((11, 1000), "not_refreshed"),
    ((12, 0), "missing_timestamp"), ((-1, 2000), "invalid_counter"),
    ((float("nan"), 2000), "invalid_counter"),
])
def test_cpu_gap_does_not_erase_independently_valid_cfs(point, issue):
    first, second = pair()
    second[POD][vi.USAGE] = point
    rows = vi.throttling(first, second, 60)
    row = rows["orders-api"]
    assert row["cpu_m"] is None and row["issues"] == [f"cpu_{issue}"]
    assert row["throttled"] == "2/10" and row["throttled_share"] == 0.2
    assert "CPU unavailable" in vi.format_throttling(rows)


def test_idle_is_distinct_from_measured_zero_even_in_old_output():
    first, _ = pair()
    idle = vi.throttling(first, {POD: sample(2000, 10, 100, 10)}, 1)["orders-api"]
    assert idle["cpu_m"] == 0 and idle["throttled"] == "0/0"
    assert idle["throttled_share"] is None and idle["issues"] == ["no_periods"]
    measured = vi.throttling(first, {POD: sample(2000, 10, 110, 10)}, 1)
    assert measured["orders-api"]["throttled_share"] == 0 and vi.format_throttling(measured) == "none"
    legacy = {"api": {"throttled_share": 0.0, "throttled": "0/0", "cpu_m": 0.0}}
    assert "unavailable" in vi.format_throttling(legacy)
    tiny = vi.throttling(first, {POD: sample(2000, 11, 5100, 11)}, 1)
    assert "1/5000" in vi.format_throttling(tiny)


def exposition(container, key, ts, cpu, periods, hits):
    labels = f'namespace="shop",pod="{POD}",container="{container}",id="/{key}"'
    return "\n".join(f"{metric}{{{labels}}} {value} {stamp}"
                     for metric, (value, stamp) in sample(ts, cpu, periods, hits).items())


def test_replacing_cgroup_cannot_be_hidden_by_a_larger_counter():
    a = vi.parse(exposition("server", "old", 1000, 1, 10, 1), "shop")
    b = vi.parse(exposition("server", "new", 2000, 50, 1000, 700), "shop")
    row = vi.throttling(a, b, 30)["orders-api"]
    assert row["issues"] == ["cfs_series_changed", "cpu_series_changed"]
    assert row["cpu_m"] is row["throttled_share"] is None


def runner(*responses):
    replies = iter(responses)

    def handle(args):
        assert args[:2] in (["get", "nodes"], ["get", "--raw"])
        value = next(replies)
        return KubeResult(False, "", "synthetic failure") if value is None else KubeResult(True, value)

    return FakeRunner(handle)


def test_one_reset_hidden_by_a_sibling_does_not_certify_pod_but_sibling_still_measured():
    start = exposition("server", "a", 1000, 5, 20, 10) + "\n" + exposition("sidecar", "b", 1000, 1, 10, 0)
    end = exposition("server", "a", 2000, 1, 1, 1) + "\n" + exposition("sidecar", "b", 2000, 10, 100, 40)
    fake = runner("node", start, "node", start, "node", end, "node", end)
    report = vi.observe_throttling(fake, "shop", 0, by_container=True)
    assert report["throttling_revision"] == 2
    assert report["throttling"]["orders-api"]["issues"] == ["cfs_counter_reset", "cpu_counter_reset"]
    by = report["throttling_by_container"]
    assert by["orders-api/server"]["throttled"] is None
    assert by["orders-api/sidecar"]["throttled"] == "40/90"


def test_incomplete_scrape_or_same_name_on_multiple_nodes_cannot_overwrite_good_data():
    start = exposition("server", "a", 1000, 1, 10, 1)
    end = exposition("server", "a", 2000, 2, 20, 2)
    unrelated = start.replace('namespace="shop"', 'namespace="another"')
    for other, reason in [(None, "incomplete_node_scrape"), ("<html>error</html>", "incomplete_node_scrape"),
                          (end, "ambiguous_node")]:
        fake = runner("a b", start, unrelated, "a b", end, other)
        row = vi.throttling(vi.cadvisor(fake, "shop"), vi.cadvisor(fake, "shop"), 1)["orders-api"]
        assert reason in row["issues"]
        assert row["cpu_m"] is row["throttled_share"] is None
        assert "synthetic failure" not in json.dumps(row)


def test_missing_first_scrape_still_collects_the_second_and_explains_empty_output():
    end = exposition("server", "a", 2000, 300, 5000, 4999)
    report = vi.observe_throttling(runner(None, "a", end), "shop", 0, by_container=False)
    assert "throttling_by_container" not in report
    assert report["cadvisor"]["throttling"]["first"]["issues"] == ["node_list_unavailable"]
    assert report["throttling"]["orders-api"]["throttled_share"] is None
    both_failed = vi.observe_throttling(runner(None, None), "shop", 0, by_container=False)
    assert not both_failed["throttling"] and "unavailable" in vi.format_throttling(both_failed["throttling"])


def test_alert_batch_records_all_four_failed_scrapes_without_exporting_sources(monkeypatch, tmp_path):
    from scripts import alert_batch
    from triage import kube, lifecycle, remediate, runner as config

    def noop(*args, **kwargs):
        pass

    stamp = "2025-01-01T00:00:00Z"
    synthetic = {"id": "example", "app": "boutique", "answer": {}}
    lifecycle_stub = SimpleNamespace(ns="shop", confirm_since=stamp, verify_healthy=noop, precheck=noop,
                                     inject=lambda *args: stamp, confirm=noop, reset=noop)
    fake = runner(*(["node-marker", None] * 4))
    monkeypatch.setattr(sys, "argv", ["alert_batch.py", "example", "--tag", "offline", "--hold", "0"])
    monkeypatch.setitem(sys.modules, "validate_injection", vi)
    monkeypatch.setattr(config, "load_dotenv", noop)
    monkeypatch.setattr(config, "cfg", lambda key: "fixture")
    monkeypatch.setattr(config, "path_cfg", noop)
    monkeypatch.setattr(kube, "KubectlRunner", lambda **kwargs: fake)
    monkeypatch.setattr(lifecycle, "load_scenarios", lambda **kwargs: [synthetic])
    monkeypatch.setattr(lifecycle, "make_lifecycle", lambda *args: lifecycle_stub)
    monkeypatch.setattr(remediate, "observe", lambda *args, **kwargs: {})
    monkeypatch.setattr(vi, "snapshot", lambda *args: {})
    monkeypatch.setattr(alert_batch, "OUT", tmp_path)
    monkeypatch.setattr(alert_batch, "wait_quiet", lambda *args: 0)
    monkeypatch.setattr(alert_batch, "Poller", lambda *args: SimpleNamespace(start=noop, stop=noop))
    monkeypatch.setattr(alert_batch, "http_json", lambda url: {"record_only": True} if url.endswith("/status") else [])
    assert alert_batch.main() == 0
    text = (tmp_path / "offline/example@fixture.json").read_text(encoding="utf-8")
    report = json.loads(text)
    assert "node-marker" not in text and "synthetic failure" not in text
    assert report["throttling_revision"] == 2 and report["confirmed"] is True
    for key in ("throttling", "throttling_by_container"):
        assert report[key] == {}
        for phase in ("first", "second"):
            assert report["cadvisor"][key][phase] == {"nodes": 1, "keys": 0, "issues": ["incomplete_node_scrape"]}

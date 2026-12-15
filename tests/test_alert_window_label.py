"""The rendered observation should use its own time span, independent of chat latency."""

import copy
import json
import time
from types import SimpleNamespace

import pytest

from scripts import alert_receiver as receiver
from triage import remediate
from triage.kube import KubeResult


def incident(**fields):
    return {
        "incident": "test",
        "cluster": "local",
        "namespace": "boutique",
        "alerts": [],
        "seconds": 9,
        **fields,
    }


def sample(seconds):
    return {
        "seconds": seconds,
        "requests": 2,
        "slow_180ms": 1,
        "share_slow": 0.5,
        "http_500": 0,
        "checkout_attempts": 2,
        "checkout_failed": 0,
        "checkout_p50_ms": 198,
        "p50_ms": 213,
        "p90_ms": 220,
        "p99_ms": 220,
    }


@pytest.mark.parametrize("source", ["observed", "before"])
def test_window_is_described_once_from_the_measurement(source):
    obs = sample(212)
    record = incident(**{source: obs})
    saved = copy.deepcopy(record)
    text = receiver.render_report(record)
    assert text.count("212 秒") == 1 and "150 秒" not in text
    assert "用时 9 秒" in text
    assert remediate.describe(obs, checkout=True) in text
    assert record == saved


def test_no_borrowing_seconds_or_measurements_from_another_observation():
    before = sample(231)
    both = receiver.render_report(incident(observed=sample(170), before=before))
    assert "最近 170 秒" in both and "231 秒" not in both
    incomplete = sample(170)
    del incomplete["seconds"]
    text = receiver.render_report(incident(observed=incomplete, before=before))
    assert "时长缺失" in text and "231 秒" not in text and "150 秒" not in text


@pytest.mark.parametrize(
    "seconds", [None, True, False, 0, -1, 0.2, "180", float("nan"), float("inf"), 2**63]
)
def test_unknown_duration_never_uses_the_setting_or_investigation_time(seconds):
    text = receiver.render_report(incident(observed=sample(seconds)))
    assert "时长缺失或无效" in text
    assert "最近" not in text and "150 秒" not in text


@pytest.mark.parametrize(
    "obs",
    [
        None,
        {},
        [],
        {"seconds": 197, "requests": 1},
        {"seconds": 197, "requests": None},
        {"seconds": 197, "requests": False},
    ],
)
def test_unavailable_or_incomplete_measurement_does_not_break_the_failure_report(obs):
    text = receiver.render_report(incident(observed=obs, error="synthetic"))
    assert "synthetic" in text and "最近" not in text and "150 秒" not in text
    assert "未取得" in text or "观测不完整" in text


@pytest.mark.parametrize("reason", ["invalid_request_complete", "frontend_logs_unavailable"])
def test_collection_error_remains_specific_even_without_seconds(reason):
    obs = {"observation_error": reason}
    text = receiver.render_report(incident(observed=obs))
    assert remediate.describe(obs, checkout=True) in text
    assert "最近" not in text and "150 秒" not in text


def test_empty_successful_sample_reports_its_real_duration():
    text = receiver.render_report(incident(observed={"requests": 0, "seconds": 240}))
    assert "最近 240 秒前端没有处理任何请求" in text and "150 秒" not in text


def test_record_only_receiver_uses_whole_span_including_poll_time(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=1_800_000_000.0)

    def now():
        return clock.now

    monkeypatch.setattr(remediate, "time", SimpleNamespace(time=now, strptime=time.strptime))
    since = receiver.utc(now() - 150)
    polls = []

    def sleep(seconds):
        clock.now += seconds

    def logs(args, timeout):
        assert f"--since-time={since}" in args
        polls.append(now())
        clock.now += 1
        return KubeResult(True, "")

    def observe(start):
        assert start == since
        return remediate.observe(
            SimpleNamespace(_run=logs),
            start,
            min_seconds=15,
            max_seconds=90,
            sleep=sleep,
            span_from_since=True,
        )

    rx = receiver.Receiver("local", tmp_path, receiver.Gate(0, 1, now), observe, None, "SYSTEM", now)
    alert = {
        "status": "firing",
        "labels": {"namespace": "boutique", "alertname": "BoutiqueSlowRequests"},
        "startsAt": since,
        "fingerprint": "example",
    }
    decision, folder = rx.handle({"alerts": [alert]}, inline=True)
    assert decision == "start" and len(polls) == 7
    record = json.loads((tmp_path / folder / "incident.json").read_text(encoding="utf-8"))
    report = (tmp_path / folder / "report.md").read_text(encoding="utf-8")
    assert record["observed"]["seconds"] == 150 + 90 + len(polls)
    assert record["prompt"] == receiver.build_prompt([alert], record["observed"])
    assert record["observed"]["seconds_basis"] == "since"
    assert "从查询起点至读取结束约 247 秒" in record["prompt"] and "从查询起点至读取结束约 247 秒" in report
    assert "最近 247 秒" not in record["prompt"] + report
    assert "150 秒" not in report and "只记录模式" in report

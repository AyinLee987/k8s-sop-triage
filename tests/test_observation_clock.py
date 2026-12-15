"""Synthetic pilot and read-only archive checks for the two public time labels."""

import json
from types import SimpleNamespace

import pytest
from test_alert_window_label import incident
from test_route_snapshot import done, poll

from scripts import alert_receiver, holmes_batch, holmes_pilot, observation_clock_repro
from triage import (
    monitor_alignment,
    observation_stats,
    population_ranks,
    remediate,
    route_prompt,
    route_snapshot,
    sample_match,
    sample_proof,
    symptom_scope,
    traffic_scope,
)
from triage.kube import KubeResult


def pilot_data(*, delayed=False, version="v4"):
    stats, _ = observation_clock_repro._measure(delayed=delayed)
    prompt = holmes_pilot.build_prompt({"symptom": "test"}, "test", "prod", stats, version)
    return {"before": stats, "prompt_version": version, "prompt": prompt, "frame": "prod"}


def public(data):
    return {"messages": [{"role": "user", "content": data["prompt"]}]}


@pytest.mark.parametrize("version", ["v2", "v3", "v4"])
@pytest.mark.parametrize("delayed", [True, False])
def test_summary_is_exactly_replayable_without_assuming_the_sleep_is_the_log_width(delayed, version):
    data = pilot_data(delayed=delayed, version=version)
    stats = data["before"]
    record = data | public(data)
    label = "从查询起点至读取结束约 247 秒，" if delayed else "轮询累计等待 45 秒，"
    assert label in data["prompt"]
    assert "最近 " not in remediate.describe(stats)
    expected = holmes_batch.expected_clock({"app": "boutique", "investigate_after_s": 123 if delayed else 0})
    assert observation_stats.current(stats, expected)
    assert holmes_batch._matches_monitor(record, expected)
    assert symptom_scope.monitor(public(data))["seconds"] == stats["seconds"]
    assert population_ranks.read(public(data))["current_template"]
    assert sample_match._measurement(record) == stats
    visible = sample_proof._public(record, stats)
    assert bool("checkout_p50_ms" in visible) == (version != "v2")
    assert (monitor_alignment._read_window(record) is not None) == (delayed and version == "v4")
    assert label in alert_receiver._observation_text(record)


@pytest.mark.parametrize("bad", [None, "", [], "other", True, "since", "elapsed"])
def test_no_timing_fallback_for_unknown_or_incompatible_labels(bad):
    data = pilot_data()
    stats = data["before"]
    stats["seconds_basis"] = bad
    assert not remediate.consistent_observation(stats)
    assert sample_match._measurement(data | public(data)) is None
    assert not holmes_batch._matches_monitor(data, "poll_wait")
    assert "无法核对" in alert_receiver._observation_text(data)
    with pytest.raises(ValueError):
        remediate.describe(stats)


@pytest.mark.parametrize("field", ["observation_revision", "summary_revision", "seconds_basis", "seconds"])
def test_missing_revision_cannot_downgrade_a_current_clock(field):
    data = pilot_data()
    data["before"].pop(field)
    assert not remediate.consistent_observation(data["before"])
    assert not holmes_batch._matches_monitor(data, "poll_wait")


@pytest.mark.parametrize("where", ["messages", "conversation_history", "prompt"])
def test_summary_shown_to_pilot_must_agree_with_the_recorded_clock(where):
    data = pilot_data()
    incorrect = data["prompt"].replace("轮询累计等待", "从查询起点至读取结束约")
    good = data | public(data)
    assert holmes_batch._matches_monitor(good, "poll_wait")
    good[where] = incorrect if where == "prompt" else [{"role": "user", "content": incorrect}]
    assert not holmes_batch._matches_monitor(good, "poll_wait")


def test_waited_seconds_are_never_used_for_nominal_alignment_even_for_a_long_integer_wait():
    data = pilot_data(delayed=True)
    data["before"]["seconds_basis"] = "poll_wait"
    data["prompt"] = data["prompt"].replace("从查询起点至读取结束约", "轮询累计等待")
    record = data | public(data)
    assert sample_match._measurement(record) == data["before"]
    assert not monitor_alignment._read_window(record)
    assert not holmes_batch._matches_monitor(record, "since")


@pytest.mark.parametrize("since", ["", None])
def test_no_since_uses_elapsed_seconds_and_never_enters_the_delayed_run_population(monkeypatch, since):
    ticks = iter((1, 201))
    clock = SimpleNamespace(time=lambda: next(ticks))
    monkeypatch.setattr(remediate, "time", clock)
    body = json.dumps(done(1, "POST /cart/checkout", 230))
    obs = remediate.observe(
        SimpleNamespace(_run=lambda *_: KubeResult(True, body)),
        since,
        min_seconds=0,
        max_seconds=0,
        span_from_since=True,
    )
    assert obs["seconds"] == 200 and observation_stats.current(obs, "elapsed")
    assert "从开始监控至读取结束约 200 秒" in remediate.describe(obs)
    assert not observation_stats.current({**obs, "since": "unexpected"}, "elapsed")


@pytest.mark.parametrize("with_rows", [True, False])
def test_zero_wait_observation_has_an_explicit_clock_and_can_still_include_requests(with_rows):
    body = json.dumps(done(1, "GET /cart", 220, 503)) if with_rows else ""
    obs = remediate.observe(
        SimpleNamespace(_run=lambda *_: KubeResult(True, body)), "start", min_seconds=0, max_seconds=0
    )
    text = alert_receiver.render_report(incident(observed=obs))
    assert "轮询累计等待 0 秒，" in text
    assert ("没有可计入" in text) == (not with_rows)
    if with_rows:
        prompt = symptom_scope.MARKER + remediate.describe(obs)
        assert symptom_scope.monitor(public({"prompt": prompt}))["http_5xx"] == 1
        assert (
            symptom_scope.monitor(public({"prompt": prompt.replace("轮询累计等待 0 秒，", "最近 0 秒")}))
            is None
        )


def test_previous_page_summary_and_extension_replay_verbatim_but_cannot_enter_new_plan():
    stats, rows, body = poll(done(1, "GET /cart", 300, 403), done(2, "POST /cart/checkout", 1))
    stats["seconds"] = 45.0
    snapshot = route_snapshot.capture(stats, rows, body)
    old = {k: v for k, v in stats.items() if k != "seconds_basis"}
    old["summary_revision"] = "http-v3"
    assert remediate.consistent_observation(old) and not observation_stats.current(old, "poll_wait")
    text = remediate.describe(old, checkout=True)
    assert text == remediate.describe(stats, checkout=True).replace("轮询累计等待 45 秒，", "最近 45 秒")
    assert text.endswith("GET /cart 返回 4xx 共 1 次。")
    note = "摘要秒数可能只含轮询等待时间。"
    assert route_prompt.section(old, snapshot).replace(note, "") == route_prompt.section(stats, snapshot)
    header = holmes_pilot.build_prompt({"symptom": "test"}, "test", "prod", old, "v4")
    data = {
        "before": old,
        "prompt_version": "v4",
        "route_count_mode": route_prompt.MODE,
        "route_counts": snapshot,
        "prompt": header + "\n\n" + route_prompt.section(old, snapshot),
    }
    record = data | public(data)
    assert route_prompt.valid_record(record)
    assert sample_match._measurement(record) == old
    assert not holmes_batch._matches_monitor(record, "poll_wait")


def test_an_archived_delayed_page_summary_still_uses_its_previous_alignment():
    data = pilot_data(delayed=True)
    old = data["before"]
    old.pop("seconds_basis")
    old["summary_revision"] = traffic_scope.PAGE_SUMMARY
    data["prompt"] = data["prompt"].replace("从查询起点至读取结束约 247 秒，", "最近 247 秒")
    assert monitor_alignment._read_window(data | public(data)) is not None
    assert not remediate.consistent_observation({**old, "seconds_basis": "since"})


@pytest.mark.parametrize("empty", [None, []])
@pytest.mark.parametrize("key", ["messages", "conversation_history"])
def test_empty_alias_requires_another_complete_transcript(empty, key):
    from test_route_prompt import record

    data = record()
    data[key] = empty
    assert not holmes_batch._matches_monitor(data, "poll_wait") and not route_prompt.valid_record(data)
    other = "messages" if key != "messages" else "conversation_history"
    data[other] = public(data)["messages"]
    assert holmes_batch._matches_monitor(data, "poll_wait") and route_prompt.valid_record(data)
    data[key] = [{"role": "user", "content": "unverified transcript"}]
    assert not holmes_batch._matches_monitor(data, "poll_wait") and not route_prompt.valid_record(data)

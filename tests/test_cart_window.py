"""Independent synthetic clock and cohort checks. No local services are started."""

import json
from copy import deepcopy

import pytest

from experiments.business import cart_window as lab


def sample(arm, error=98, success=None):
    success = success if success is not None else 225 if arm == "shared" else 140
    get = error + 5
    post = success
    http = {
        "get_ms": get,
        "post_ms": post,
        "get_lead_ns": 5_000_000,
        "get_error_ns": (error - 1) * 1_000_000,
        "get_end_ns": error * 1_000_000,
        "post_end_ns": post * 1_000_000,
        "all": {
            "requests": 2,
            "http_500": 1,
            "slow_180ms": int(post >= 180) + int(get >= 180),
            "slow_non_error": int(post >= 180),
            "p50_ms": max(get, post),
        },
    }
    if error >= 120:
        http["window"] = http["all"].copy()
    else:
        http["window"] = {
            "requests": 1,
            "http_500": 0,
            "slow_180ms": int(post >= 180),
            "slow_non_error": int(post >= 180),
            "p50_ms": post,
        }
    acquired = 88_000 if arm == "shared" else 3_000
    return {
        "arm": arm,
        "http": http,
        "cache_us": {
            "fail_enter": 1_000,
            "add_wait": 3_000,
            "fail_release": 88_000,
            "add_acquired": acquired,
            "set_enter": acquired + 200,
            "set_done": acquired + 135_200,
        },
    }


@pytest.fixture
def capture():
    return {
        "version": 1,
        "revision": lab.upstream.REVISION,
        "cutoff_ms": 120,
        "warmup": [sample("isolated", error=130, success=200), sample("shared", success=340)],
        "pairs": [
            [sample("shared"), sample("isolated")],
            [sample("isolated", error=113), sample("shared", error=101, success=231)],
        ],
    }


def test_preassigned_window_and_paired_medians(capture):
    saved = deepcopy(capture)
    analysis = lab.analyze(capture)
    assert saved == capture
    assert analysis["scheduled"] == analysis["only_add_in_both"] == analysis["crossed_180ms"] == 2
    assert analysis["arms"]["shared"]["post_ms"] == 228
    assert analysis["arms"]["isolated"]["post_ms"] == 140
    assert analysis["median_post_delta_ms"] == 88 and analysis["median_slot_wait_delta_us"] == 85000
    assert analysis["common_cutoff_range_ms"] == [114, 140]
    assert [p["post_delta_ms"] for p in analysis["pairs"]] == [85, 91]


@pytest.mark.parametrize(
    "end,excluded,common",
    [
        (119_999_999, True, [120, 140]),
        (120_000_000, False, [121, 140]),
        (120_000_001, False, [121, 140]),
        (139_999_999, False, [140, 140]),
        (140_000_000, False, None),
    ],
)
def test_boundary_is_inclusive_and_no_cohort_selection(capture, end, excluded, common):
    crossed = sample("isolated", error=end // 1_000_000)
    crossed["http"]["get_end_ns"] = end
    capture["pairs"][0][1] = crossed
    result = lab.analyze(capture)
    assert result["scheduled"] == 2
    assert result["common_cutoff_range_ms"] == common
    assert result["only_add_in_both"] == result["crossed_180ms"] == 1 + int(excluded)
    assert result["arms"]["isolated"]["included_5xx"] == int(not excluded)
    assert result["pairs"][0]["crossed_180ms"] is (True if excluded else None)
    assert result["median_post_delta_ms"] == 88


def test_same_window_but_no_threshold_crossing_is_kept(capture):
    capture["pairs"][1][0] = sample("isolated", success=180)
    result = lab.analyze(capture)
    assert result["only_add_in_both"] == 2 and result["crossed_180ms"] == 1
    assert result["pairs"][1]["crossed_180ms"] is False


@pytest.mark.parametrize(
    "key,value",
    [
        ("revision", None),
        ("version", True),
        ("cutoff_ms", 120.0),
        ("cutoff_ms", 121),
        ("pairs", []),
        ("warmup", None),
        ("other", 42),
    ],
)
def test_reject_wrong_envelope(capture, key, value):
    capture[key] = value
    with pytest.raises(ValueError):
        lab.analyze(capture)


@pytest.mark.parametrize(
    "mutation", ("missing", "same", "order", "unknown", "taint", "warm", "clock", "late", "offset")
)
def test_bad_trial_cannot_be_ignored(capture, mutation):
    pair = capture["pairs"][0]
    if mutation == "missing":
        pair.pop()
    elif mutation == "same":
        pair[0] = pair[1]
    elif mutation == "order":
        pair.reverse()
    elif mutation == "unknown":
        pair[0]["arm"] = "other"
    elif mutation == "taint":
        pair[1]["session"] = "unexpected"
    elif mutation == "warm":
        capture["warmup"][1]["http"]["window"]["slow_non_error"] = True
    elif mutation == "clock":
        pair[0]["http"]["post_end_ns"] = 121_000_000
    elif mutation == "late":
        pair[0]["http"]["get_error_ns"] = 100_000_000
    else:
        pair[0]["http"]["get_lead_ns"] = 0.0
    with pytest.raises(ValueError):
        lab.analyze(capture)


@pytest.mark.parametrize("scope", ["window", "all"])
@pytest.mark.parametrize("key", lab.METRICS)
def test_replay_verifies_each_monitor_metric(capture, scope, key):
    capture["pairs"][1][1]["http"][scope][key] += 1
    with pytest.raises(ValueError):
        lab.analyze(capture)


@pytest.mark.parametrize(
    "key,bad",
    [
        ("fail_enter", 3500),
        ("fail_release", 2),
        ("add_acquired", 87999),
        ("set_enter", 82000),
        ("set_done", 21900),
        ("set_done", 250000),
        ("set_done", 4_000_001),
        ("add_wait", 3000.0),
        ("add_wait", True),
        ("foreign", 0),
    ],
)
def test_cache_clock_rejected_when_not_nested_or_strict(capture, key, bad):
    capture["pairs"][0][0]["cache_us"][key] = bad
    with pytest.raises(ValueError):
        lab.analyze(capture)


def test_replay_does_not_touch_source_or_network(tmp_path, monkeypatch, capture, capsys):
    source = tmp_path / "source"
    old, new = tmp_path / "capture", tmp_path / "replay"
    calls = []

    def run(path, n):
        calls.append((path, n))
        return capture

    monkeypatch.setattr(lab, "capture", run)
    assert lab.main(["--source", str(source), "--pairs", "2", "--out", str(old)]) == 0
    saved = old.read_bytes()
    assert lab.main(["--replay", str(old), "--out", str(new)]) == 0
    assert saved == new.read_bytes()
    assert calls == [(source, 2)]
    for args in (
        ["--replay", str(old), "--out", str(new)],
        ["--replay", str(old), "--pairs", "2", "--out", str(tmp_path / "new")],
    ):
        with pytest.raises(SystemExit):
            lab.main(args)
    assert saved == new.read_bytes()
    obj = json.loads(saved)
    obj["analysis"]["only_add_in_both"] = 0
    old.write_text(json.dumps(obj), encoding="utf8")
    out = tmp_path / "other"
    with pytest.raises(SystemExit):
        lab.main(["--replay", str(old), "--out", str(out)])
    assert not out.exists()
    assert "Traceback" not in capsys.readouterr().err


def test_reject_incomplete_or_invalid_count_before_build(tmp_path, monkeypatch):
    monkeypatch.setattr(lab.upstream, "copy_sources", lambda *a: pytest.fail("unexpected source access"))
    for n in (None, True, 0, 21, -1):
        with pytest.raises(ValueError):
            lab.capture(tmp_path, n)

"""The loopback observations are read locally. No npm, gRPC or cluster needed."""

import hashlib
import math

import pytest

from experiments.business import currency_loop as lab


def test_sample_and_balanced_design():
    data = lab.read_record()
    normalized = lab.RECORDED.read_bytes().replace(b"\r\n", b"\n")
    assert (
        hashlib.sha256(normalized).hexdigest()
        == "4fb5fa7beccb48fcdb6154123f5c0a25a7736a04d2a893fc670226a92932553a"
    )
    summary = lab.summarize(data)
    assert summary["main_calls"] == 120 and summary["extra_calls"] == 40
    assert all(stats["consistent_timings"] == 15 for stats in summary["observations"].values())
    assert summary["observations"]["block"]["early_detected"] == 15
    assert summary["observations"]["block"]["reset_detected"] == 0
    assert summary["primary_abs_change_ms"]["direct"] == {"n": 40, "median": 0.625, "max": 3.528}
    for offset in range(0, 60, 12):
        assert len(set(lab.schedule()[offset : offset + 12])) == 12


def test_early_and_reset_are_evaluated_on_the_same_requests():
    data = lab.read_record()
    for p in lab._PATHS:
        assert lab.results(data, p) == {"healthy_hit": 5, "slow_ambiguous": 15}
        assert lab.results(data, p, "early") == {"healthy_hit": 5, "slow_ambiguous": 10, "slow_hit": 5}
        assert lab.results(data, p, "lag") == {"healthy_hit": 5, "slow_ambiguous": 10, "slow_excluded": 5}
    assert lab.results(data, "direct", "lag", True) == {"healthy_hit": 5, "slow_hit": 10, "slow_wrong": 5}
    assert lab.results(data, "direct", "early", True) == {"healthy_hit": 5, "slow_hit": 15}
    assert lab.results(data, "shared", "early", True) == {
        "healthy_hit": 5,
        "slow_hit": 5,
        "slow_ambiguous": 10,
    }


def test_no_visible_oracle_and_no_pick_when_conflicting():
    pair = [160, 180]
    assert lab.possible(pair) == {"queue", "block", "relay"}
    assert lab.possible(pair, "shared", 110) == lab.possible(pair)
    assert lab.possible(pair, "direct", 60) == {"block", "queue"}
    assert lab.possible(pair, "direct", 39.999, 100) == set()
    assert lab.possible(pair, "direct", 60, 39.999) == {"queue"}
    assert lab.possible(pair, "direct", 40, 40) == lab.possible(pair)
    assert lab.possible([1, 200], "direct", 2, 120) == set(lab._MODES)
    assert lab.possible([50, 50]) == set(lab._MODES)


@pytest.mark.parametrize("bad", [None, 1j, float("inf"), math.nan, -0.01, True, "1"])
def test_invalid_times(bad):
    with pytest.raises(ValueError):
        lab.possible([bad, 201])


@pytest.mark.parametrize(
    "mutate",
    [
        lambda q: q["rows"].pop(),
        lambda q: q["rows"].reverse(),
        lambda q: q["rows"][0]["baseline"].update(ticks=0),
        lambda q: q["rows"][0]["seen"]["b"].update(entry=0),
        lambda q: q["rows"][0]["pair"][0].update(elapsed=32),
        lambda q: q["rows"][0]["check"].update(send=22),
        lambda q: q["rows"][0]["chunks"][0].update(sent=-1),
        lambda q: q["rows"][0].update(probe="none"),
    ],
)
def test_reject_bad_provenance(mutate):
    data = lab.read_record()
    mutate(data)
    with pytest.raises(ValueError):
        lab.summarize(data)


def test_keep_inconclusive_data_and_show_unexpected_timing():
    data = lab.read_record()
    r = next(r for r in data["rows"] if r["mode"] == "block" and r["probe"] == "direct")
    r["early"] = 60
    r["seen"]["b"]["dispatch"] = 1
    summary = lab.summarize(data)
    assert summary["classification"]["direct/early/observed"]["slow_ambiguous"] == 1
    assert summary["observations"]["block"]["consistent_timings"] == 14


def test_new_file_only(tmp_path):
    data = lab.read_record()
    p = tmp_path / "sample.jsonl"
    lab.write_record(data, p)
    assert lab.read_record(p) == data
    with pytest.raises(FileExistsError):
        lab.write_record(data, p)

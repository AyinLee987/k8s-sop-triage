"""R415. Known frequency, missing collectors, and peer availability."""

from scripts import partial_silence as p


def test_respect_half_open_boundaries_and_low_frequency():
    ts = [-600000, -420000, -330000, -240000, -150000, -60000]
    assert p.eligible(ts, 0) == 6
    assert p.eligible([-550000, -430000, -310000, -190000, -70000], 0) is None
    assert p.eligible([-350000, -300000, -250000, -200000, -150000], 0) is None
    assert p.eligible([-600001, -300000, -240000, -180000, -120000], 0) is None
    assert p.eligible([-600000, -300000, -240000, -180000, -120000], 0) is None
    sample = {"db_001": [(ts + [180000], []), (ts + [0], []), (ts + [600000], [])]}
    assert p.support(sample, 0, 180000) == {"db_001": [3, 2]}
    assert p.support(sample, 0, 600000) == {"db_001": [3, 1]}


def test_dont_promote_a_runner_up_or_use_silent_peer():
    v = {"db_001": [5, 3], "db_002": [5, 1], "docker_002": [3, 1]}
    assert p.decide(v)[0] == "db_001"
    v["docker_002"] = [1, 1]
    pick, meta = p.decide(v)
    assert pick is None and meta["state"] == "whole"
    assert meta["silent"] == ["docker_002"]
    v["docker_002"] = [4, 3]
    assert p.decide(v)[1]["state"] == "other"
    v["db_002"] = [0, 0]
    assert not p.decide(v)[1]["testable"]


def test_tie_and_absent_are_separate_from_no_gap():
    v = {"db_001": [5, 3], "db_002": [10, 6]}
    assert p.decide(v)[1]["state"] == "tie"
    assert p.decide({"db_001": [3, 0], "db_002": [1, 0]})[1]["state"] == "none"
    assert p.decide({"db_001": [0, 0]})[1]["state"] == "gap"


def test_late_start_rebuilds_support_and_unlabelled_has_no_late_call():
    ts = list(range(-300000, 0, 60000))
    obs = {
        "db_001": [(ts, [2] * 5), (ts + [0], [5] * 6)],
        "db_002": [(ts + [0], [2] * 6)],
    }
    v = p.page("demo", 0, obs, True)
    assert v["picks"]["main"] == "db_001"
    assert v["picks"]["late"] is None
    assert v["picks"]["mapped"] == "db_003"
    neg = p.page("demo", 0, obs, False)
    assert "late" not in neg["modes"] and neg["picks"]["late"] is None

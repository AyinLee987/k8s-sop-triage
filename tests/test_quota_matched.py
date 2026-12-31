import pytest

from scripts import quota_matched as r


def test_rank_only_compares_one_duration():
    rows = {
        "a": {"drop": True, "ratio": "1/2", "span": 20},
        "b": {"drop": False, "ratio": "2/3", "span": 20},
    }
    result = r.choices(rows, 5)
    assert result["Bu"] == [None, "multiple"]
    assert result["Ar"] == ["a", "ok"] and result["Br"] == ["b", "ok"]
    rows["b"]["span"] = 30
    assert r.choices(rows, 5)["Br"] == [None, "duration"]


@pytest.mark.parametrize("ratio,flag", [(None, "conflict"), ("2/4", "tie")])
def test_no_arbitrary_winner(ratio, flag):
    pool = {"x": {"ratio": "1/2", "span": 30}, "y": {"ratio": ratio, "span": 30}}
    assert r.decision(pool, True) == [None, flag]


def test_only_current_version_and_available_observations():
    raw = [
        [[1, 1, 2], "x", 4, 2, 8, 10],
        [[3, 3, 5], "x", 4, 8, 8, 10],
        [[2, 2, 3], "x", 3, 6, 8, 10],
    ]
    assert r.old_reading(raw, 4, "x", 4) == {"batch": 2, "ratio": "1/4", "span": 10}
    raw.append([[4, 1, 2], "x", 4, 7, 8, 10])
    assert r.old_reading(raw, 4, "x", 4)["ratio"] is None


def test_frozen_source_sizes():
    assert [len(r.verified()[mode]) for mode in ("history", "snapshot")] == [42, 11]

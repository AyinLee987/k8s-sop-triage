"""Synthetic incident windows and identifiers only."""

import pytest

from scripts.incident_pair import summary


def records():
    return [
        {
            "group": "redis" if i < 4 else "other",
            "incident": f"event-{i}",
            "window": [i * 10, i * 10 + 5],
            "obs": f"hash-{i}",
            "ready": True,
        }
        for i in range(12)
    ]


def test_only_counts_and_gate_are_returned():
    result = summary(records())
    assert set(result) == {"all", "redis", "other", "advance"}
    for key, n in (("all", 12), ("redis", 4), ("other", 8)):
        assert result[key] == {
            "n": n,
            "ready": n,
            "overlap_pairs": 0,
            "incident_pairs": 0,
            "obs_pairs": 0,
            "independent": n,
        }
    assert result["advance"] is True


def test_closed_windows_and_chain_are_not_a_single_conflict_group():
    rows = records()
    # The first window touches both of the next two, which are disjoint.
    rows[0]["window"] = [5, 20]
    rows[1]["window"] = [0, 5]
    rows[2]["window"] = [20, 20]
    result = summary(rows)
    assert result["redis"]["overlap_pairs"] == 2
    assert result["redis"]["independent"] == 3
    assert result == summary(rows[::-1])


def test_pair_counts_include_unready_and_cross_group_matches():
    rows = records()
    rows[1].update(incident="event-0", obs="hash-0")
    rows[4].update(incident="event-0", obs="hash-0", window=[0, 1], ready=False)
    rows[5].update(obs="hash-2")
    result = summary(rows)
    assert result["all"] == {
        "n": 12,
        "ready": 11,
        "overlap_pairs": 1,
        "incident_pairs": 3,
        "obs_pairs": 4,
        "independent": 9,
    }
    assert result["redis"]["independent"] == 3
    assert result["other"]["independent"] == 7


def test_different_conflicts_can_share_one_endpoint():
    rows = records()
    rows[0]["incident"] = rows[1]["incident"]
    rows[0]["obs"] = rows[2]["obs"]
    rows[3]["window"] = [0, 4]
    assert summary(rows)["redis"]["independent"] == 3


@pytest.mark.parametrize("key", ["incident", "obs"])
def test_matching_one_key_excludes_an_otherwise_different_record(key):
    rows = records()
    rows[1][key] = rows[0][key]
    assert summary(rows)["redis"]["independent"] == 3


def test_advance_requires_eight_ready_and_two_independent_redis():
    rows = records()
    for i in (2, 3, 10, 11):
        rows[i].update(ready=False, window=None, obs=None)
    rows[4]["incident"] = rows[5]["incident"]
    result = summary(rows)
    assert result["all"]["ready"] == 8
    assert result["all"]["independent"] == 7
    assert result["advance"] is True
    rows[9]["ready"] = False
    assert summary(rows)["advance"] is False
    rows[9]["ready"] = True
    rows[1]["obs"] = rows[0]["obs"]
    assert summary(rows)["advance"] is False


def test_missing_values_do_not_conflict_or_qualify():
    rows = records()
    for i, row in enumerate(rows):
        row.update(ready=False, window=None, obs=None if i % 2 else "")
    result = summary(rows)
    assert result["all"]["obs_pairs"] == result["all"]["overlap_pairs"] == 0
    assert result["all"]["independent"] == 0
    assert result["advance"] is False


@pytest.mark.parametrize(
    "change",
    [
        {"window": None},
        {"obs": None},
        {"obs": " "},
        {"window": [2, 1]},
        {"window": [False, 4]},
        {"incident": ""},
        {"group": "other"},
    ],
)
def test_invalid_rows_fail_closed(change):
    rows = records()
    rows[0].update(change)
    with pytest.raises(ValueError):
        summary(rows)


def test_wrong_total_fails_closed():
    with pytest.raises(ValueError):
        summary(records()[:-1])


def test_numeric_ready_is_invalid():
    rows = records()
    rows[0]["ready"] = 1
    with pytest.raises(TypeError):
        summary(rows)

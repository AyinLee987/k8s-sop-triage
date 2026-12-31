import pytest

from scripts import cart_selection_score as t


def row(i, hit=(), unknown=(), mixed=(1, 3)):
    choices = {m: [1, 2] for m in t.s.METHODS}
    choices["mixed"] = list(mixed)
    values = {i: t.LINE - int(i not in hit) for i in t.UNIVERSE - set(unknown)}
    return dict(window=i, **t.evaluate(choices, values))


def test_exact_random_without_replacement_and_inclusive_cutoff():
    x = row(1, (3,), [2])
    assert x["slots"]["indexed"]["ids"] == [3, 1]
    assert x["slots"]["whole"]["unknown"] == [2]
    assert x["slots"]["mixed"]["hits"] == [3]
    assert x["delta"] == [0, 1]
    assert t.summary([x])["random"] == {
        "windows": [1, 12],
        "hits": [1, 12],
        "unknown": [1, 12],
    }
    assert t.summary([row(1, t.UNIVERSE)])["random"]["windows"] == [1, 1]


def test_missing_shared_and_extreme_ranks():
    x = row(1, (), [1])
    assert x["delta"] == [0, 0]
    assert x["overlap"] == 1 and x["overlap_bounds"] == [1, 2]
    assert row(1, (), [3, 4])["overlap_bounds"] == [0, 2]
    assert row(1, (2, 3), [1])["overlap_bounds"] == [1, 2]
    assert row(1, (2,), [3])["delta"] == [-1, 0]


def test_decision_checks_all_conditions():
    gains = [row(1, (3,)), row(2, (3,))]
    assert t.promote(t.summary(gains))
    assert not t.promote(t.summary(gains[:1]))
    assert not t.promote(t.summary([*gains, row(3, (2,))]))
    assert not t.promote(t.summary([row(1, (3,), [1]), row(2, (3,), [2])]))
    for x in gains:
        x["slots"]["post"] = x["slots"]["mixed"]
    assert not t.promote(t.summary(gains))


def test_no_resampling_invalid_slots():
    with pytest.raises(ValueError):
        row(1, mixed=(1, 1))


def test_recompute():
    obj = t.verified()
    assert sum(g["known"] for g in obj["arms"].values()) == obj["stats"]["known"]
    assert all(len(w["slots"]) == 6 for w in obj["windows"])

"""Recover cadence only when the chosen phase predicts the second half without refitting."""

from fractions import Fraction
from random import Random

import pytest

from scripts import cadence_score as c


def sample(n=341, phase=4):
    return tuple(i % 17 == phase for i in range(n))


def test_frozen_phase_can_fail_even_when_both_halves_have_a_perfect_cycle():
    x = sample()
    n = len(x)
    half = n // 2
    observed, record = c.compare(c.bitset(x), n)
    assert observed == 1 and record["period"] == 17 and record["phase"] == 5
    assert record["train"]["hits"] == 10 and record["test"]["hits"] == 10
    z = x[:half] + sample(phase=5)[half:]
    score, other = c.compare(c.bitset(z), n)
    assert other["test"]["hits"] == 0 and score == 0
    assert c.exceed(z, score, 11, 32, 14) == 14
    assert c.evaluate((False,) * 341, 0) == {
        "n": 341,
        "long": [0, 0],
        "state": "insufficient",
    }
    assert c.evaluate(sample(169), 0)["state"] == "insufficient"
    assert c.evaluate(sample(340)[:170] + (False,) * 170, 0)["state"] == "insufficient"


def test_fit_against_explicit_grid_including_ties():
    rng = Random(73)
    for series in [
        sample(331),
        (False,) * 340,
        *(tuple(rng.randrange(7) == 0 for _ in range(n)) for n in (170, 211, 330, 377)),
    ]:
        n = len(series)
        train = series[: n // 2]

        def f(pair, train=train):
            p, s = pair
            preds = train[s - 1 :: p]
            return Fraction(2 * sum(preds), sum(train) + len(preds))

        winner = max(((p, s) for p in range(5, 33) for s in range(1, p + 1)), key=f)
        assert c.fit(c.bitset(series), n)[:2] == winner


def test_no_disjoint_claim_with_missing_or_overlapping_columns():
    keys = c.source.NEW
    v = dict(zip(keys, [3, 4, 4, 3], strict=True))
    assert c.cue(keys, v)["correct"] == 4 and c.cue(keys, v)["disjoint"]
    assert not c.cue(keys, dict.fromkeys(keys, 3))["disjoint"]
    assert c.cue(keys, dict.fromkeys(keys, 3))["ties"] == 4
    v["H02"] = None
    d = c.cue(keys, v)
    assert d["disjoint"] is None and d["guesses"]["H03"] == "unavailable"
    # Non-overlapping groups do not imply perfect leave-one-out predictions.
    v.update({"H02": 50, "H03": 4})
    assert c.cue(keys, v)["correct"] < 4 and c.cue(keys, v)["disjoint"]


def test_compression_retains_order_and_reserves_one_deletion():
    p = {
        "n": 5,
        "routes": {"cart": 5},
        "slow": [1, 3],
        "ambient": [1],
        "completion_slow": [3, 4],
    }
    x = c.sequence(p)
    assert x["start"] == (True, False, True, False, False)
    assert x["user"] == (False, True, False, False)
    assert x["complete"] == (False, False, True, True, False)
    assert x["drop_middle"] == (True, False, False, False)
    for k, v in (
        ("slow", [0, 3]),
        ("ambient", [6]),
        ("completion_slow", [4]),
        ("slow", [1, 1]),
    ):
        with pytest.raises(ValueError):
            c.sequence({**p, k: v})


def test_null_does_not_preserve_order_but_keeps_block_sizes(monkeypatch):
    series = sample(203)
    details = []

    def check(mask, n):
        seq = [bool(mask & (1 << i)) for i in range(n)]
        details.append(seq)
        assert [sum(seq[j : j + 32]) for j in range(0, n, 32)] == [
            sum(series[j : j + 32]) for j in range(0, n, 32)
        ]
        return Fraction(1, 2), None

    monkeypatch.setattr(c, "compare", check)
    assert c.exceed(series, Fraction(1, 2), 21, 32, 5) == 5
    assert len({tuple(x) for x in details}) == 5


def test_replay_published_inputs_and_preserve_ineligible_controls():
    r = c.verified()
    inputs = c.load_inputs()
    assert sum(p["front"]["n"] for p in inputs.values()) == 1764
    assert r["match_distributions"] and r["recovered_both"]
    for name, n in (("fresh", 4), ("with_earlier", 5)):
        assert all(
            col["disjoint"] and col["correct"] == n
            for col in r["columns"][name].values()
        )
    for k in ("H01", "H04", "FL08"):
        assert r["cycle"][k]["start"]["state"] == "insufficient"
    for k, hits in (("H02", 11), ("H03", 9)):
        result = r["cycle"][k]
        assert result["start"]["period"] == 17
        assert result["start"]["test"]["hits"] == hits
        assert result["start"]["exceed"] == {"global": 0, "blocks": 0}
        assert result["drop_middle"]["test"]["hits"] == 0

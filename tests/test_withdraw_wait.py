"""R422. Paired prompts change exactly four numbers."""

import json
from collections import Counter

import pytest

from scripts import withdraw_wait as w


def test_coarsening_keeps_true_range_including_equal_and_empty():
    for n in range(25):
        for i in range(n + 1):
            for j in range(i, n + 1):
                lo, hi = w.widen(n, [i, j])
                assert 0 <= lo <= i <= j <= hi <= n
                assert i - 5 * lo in range(5) and (n - j) - 5 * (n - hi) in range(5)
    for bounds in [[2, 1], [-1, 0], [1, 3], [True, 2]]:
        with pytest.raises(ValueError):
            w.widen(2, bounds)


def test_blinded_repetitions_have_identical_prompts_and_only_counts_change():
    plan, stage = w.prepare()
    assert plan == w.h.get(w.DOC) and w.h.digest(plan) == w.DIGEST
    assert len(stage.jobs) == 52
    prompts = {tuple(job): stage.prompts[j] for j, job in stage.jobs.items()}
    assert len(prompts) == 52
    for k in w.h.get(w.source.DOC)["panels"]:
        for arm in "WF":
            assert prompts[k, arm + "1"] == prompts[k, arm + "2"]
        full, small = [prompts[k, a].rsplit("\n", 1) for a in ("F1", "W1")]
        assert full[0] == small[0] and w.less(json.loads(full[1])) == json.loads(
            small[1]
        )
    for chunk in (list(stage.jobs.values())[:26], list(stage.jobs.values())[26:]):
        assert sorted(Counter(a[0] for _, a in chunk[::2]).values()) == [6, 7]

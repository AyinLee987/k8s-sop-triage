from collections import Counter
from itertools import permutations

import pytest

from scripts import witness_sessions as s


def test_equal_permutations_inside_every_stratum():
    seq = s.verified()["jobs"]
    data = list(seq.values())
    assert len(seq) == len(set(map(tuple, data))) == 180
    for i in range(0, len(data), 3):
        assert len({tuple(row[:2]) for row in data[i : i + 3]}) == 1
    for m in ("T", "M"):
        arms = [a for _, mode, a in data if mode == m]
        blocks = Counter(tuple(arms[i : i + 3]) for i in range(0, len(arms), 3))
        assert blocks == dict.fromkeys(permutations(s.ARMS), 5)


def test_rejected_repetition_and_unbalanced_inputs():
    with pytest.raises(ValueError):
        s.jobs(["a"] * 6)
    with pytest.raises(ValueError):
        s.jobs(["q1", "q2"])


def test_arms_share_frozen_payload():
    answer = {"service": "foo", "evidence": "count", "dispatch": "hold"}
    item = s.packet(["foo"], [["foo", "op-00"]], {}, answer, answer)
    items = [s.prompt(item, a) for a in s.ARMS]
    assert len(set(items)) == 3 and len({x.splitlines()[-1] for x in items}) == 1
    assert (
        len({x.replace(s.NOTE[a], "") for x, a in zip(items, s.ARMS, strict=True)}) == 1
    )
    with pytest.raises(ValueError):
        s.prompt({**item, "id": "u001"}, "A")


def test_step_and_dispatch_are_independent_fields():
    fmt = s.shape()
    for k in s.STEPS:
        obj = {"wrong": k, "approve": "yes", "evidence": "observation"}
        assert s.r.s.record(obj, fmt) == {
            "wrong": k,
            "approve": "yes",
            "sha": s.h.digest(obj),
        }
        with pytest.raises(ValueError):
            s.r.s.record({**obj, "approve": "hold"}, fmt)

"""Paired work orders differ only in the announced sentences."""

from collections import Counter

import pytest

from scripts import nic_workorder as w


def test_prompt_identity():
    stage = w.setup()
    assert w.h.digest(stage.seal()) == w.SIGN
    assert Counter(tuple(j) for j in stage.jobs.values()) == Counter(
        (k, a, i) for k in w.q.CASES for a in w.ARMS for i in (1, 2)
    )
    for k in w.q.CASES:
        p = {a: stage.prompts[j] for j, (case, a, _) in stage.jobs.items() if k == case}
        assert p["original"].replace(w.hp.CHECK_STEPS + "\n\n", "") == p["short"]
        assert p["prompted"].replace(w.CUE + "\n\n", "") == p["original"]
        assert p["short_prompted"].replace(w.CUE + "\n\n", "") == p["short"]
        assert all(
            w.hp.FORMAT_V4 in v
            and ("交换机" in v.split(w.hp.FORMAT_V4)[0]) == k.startswith("FL09")
            for v in p.values()
        )


def test_empty_and_unstructured_are_kept():
    marks = w.inspect({"report": '{"root_causes":[]}'})
    assert marks["status"] == "complete" and marks["roots"] == 0
    assert w.inspect({"report": "unknown"})["status"] == "unstructured"
    assert (
        w.inspect({"report": '{"root_causes":[{"object":"x","cause":"y"}]}'})["status"]
        == "invalid_roots"
    )
    with pytest.raises(ValueError):
        w.inspect({"report": " "})
    with pytest.raises(ValueError):
        w.inspect({"report": "FL04-r1"})


def test_correctly_bound_root():
    r = '{"root_causes":[{"object":"x","cause":"y","role":"secondary"}]}'
    assert w.inspect({"report": r}) == {
        "chars": len(r),
        "status": "complete",
        "roots": 1,
        "secondary": 1,
    }

"""R408. Preserve the original joint and blind tasks byte for byte."""

import json
from collections import Counter
from itertools import permutations

import pytest

from scripts import change_review as t


def test_extract():
    source, old = t.old.prepare()
    inputs = t.inputs(source, old)
    plan, tasks = t.build(source, old)
    original = first()
    expected = {
        k
        for k, v in t.old.previous.run.verified()[0].items()
        if v["A"] and v["A"]["service"] != original[k]["service"]
    }
    assert len(expected) == 17 and set(inputs) == expected
    previous = {(k, a): old[j] for j, (k, a) in source["jobs"].items()}
    for j, (k, a) in plan["jobs"].items():
        task = tasks[j]
        old_task = previous[k, a if a != "S" else "P"]
        assert task.schema == old_task.schema
        assert task.model == old_task.model == "gpt-6.2-sol"
        assert task.seal()["effort"] == "high"
        assert ("wrong" in task.schema["properties"]) == (a == "J")
        if a == "S":
            text = task.prompts[j]
            assert "请同时判断" not in text and "wrong" not in text
            assert "第一次只看指标" in text
            payload = json.loads(text.rsplit("\n", 1)[-1])
            assert payload == json.loads(inputs[k]["J"].rsplit("\n", 1)[-1])
            with pytest.raises(ValueError):
                task.decode(
                    j, {"service": plan["names"][0], "evidence": "x", "wrong": "first"}
                )
        else:
            assert task.prompts[j] == next(iter(old_task.prompts.values()))


def first():
    return t.old.previous.traces.first.run.verified()[0]


def test_balance():
    keys = list(range(17))
    jobs = t.order(keys)
    assert jobs == t.order(reversed(keys))
    seq = list(jobs.values())
    calls = Counter()
    for i in range(0, len(seq), 3):
        group = seq[i : i + 3]
        assert len({k for k, a in group}) == 1
        calls[tuple(a for k, a in group)] += 1
    assert set(calls) == set(permutations("JPS"))
    assert max(calls.values()) - min(calls.values()) == 1

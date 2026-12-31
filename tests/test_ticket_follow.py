"""R405. Keep the second reading and its order independent of the label."""

import json
from collections import Counter
from itertools import permutations

import pytest

from scripts import ticket_follow as r


@pytest.mark.parametrize("n", [1, 5, 24, 53, 78])
def test_order(n):
    keys = list(map(str, range(n)))
    seq = r.schedule(keys)
    assert seq == r.schedule(keys[::-1]) and len(seq) == 4 * n
    blocks = Counter()
    rows = list(seq.values())
    for i in range(0, len(rows), 4):
        group = rows[i : i + 4]
        assert len({k for k, a in group}) == 1
        blocks[tuple(a for k, a in group)] += 1
    counts = [blocks[p] for p in permutations("ABDM")]
    assert max(counts) - min(counts) <= 1 and sum(counts) == n


def inputs():
    names = ["ts-a", "ts-b"]
    page = {"eligible": True, "samples": [600, 60], "metrics": [["ts-a_cpu", 1.0]]}
    data = {"services": names, "pages": dict.fromkeys("xyz", page)}
    row = {"service": "ts-a", "dispatch": "hold", "sha": "do not display"}
    first = {"x": row, "y": None, "z": row}
    trace = {
        "x": {"trace": [["ts-b", "op_4", None, None, 0.0]], "eligible": True},
        "z": {"trace": [], "eligible": False},
    }
    return data, first, trace


def test_materials_and_visibility():
    data, first, trace = inputs()
    plan, task = r.build(data, first, trace)
    assert plan["seal"]["model"] == "gpt-6.2-sol" and plan["seal"]["effort"] == "high"
    assert len(task.jobs) == 4 and all(k == "x" for k, _ in task.jobs.values())
    text = {a: task.prompts[j] for j, (k, a) in task.jobs.items()}
    assert text["B"] == text["D"] and "do not display" not in text["A"]
    assert text["M"] == r.t.prompt(data["services"], data["pages"]["x"])
    a, b, m = (json.loads(text[k].rsplit("\n", 1)[-1]) for k in "ABM")
    assert a.pop("补充追踪前的登记") == {"service": "ts-a", "dispatch": "hold"}
    assert a == b
    assert b["分界后累计秒数"]["60"].pop("trace") == trace["x"]["trace"]
    assert b == m


def test_label_based_exclusion_unavailable():
    data, first, trace = inputs()
    del trace["z"]
    with pytest.raises(ValueError):
        r.build(data, first, trace)

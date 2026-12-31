"""Check the identity, alias and position independently in both passes."""

import json
from collections import Counter
from copy import deepcopy

import pytest

from scripts import leading_name as r


def test_positions():
    for seed in (r.SEED, r.SEED + 1):
        seq = list(r.schedule(range(14), seed).values())
        assert len(seq) == 56
        for i in range(4):
            counts = Counter(a for k, a in seq[i::4])
            assert sorted(counts.values()) == [3, 3, 4, 4]
        for i in range(0, 56, 4):
            assert len({k for k, a in seq[i : i + 4]}) == 1
            assert {a for k, a in seq[i : i + 4]} == set("OFUV")


def test_repeated_name_is_hidden_consistently():
    ops = ["find ts.a", "find ts.a", "op_0", "x", "x", "aRepository.find"] + list(
        "bcdef"
    )
    rows = [[str(i), op, None, None, 0] for i, op in enumerate(ops)]
    source = deepcopy(rows)
    pages, meta = r.screens(rows)
    assert meta["ranks"] == [1, 2] and meta["services"] == ["0", "1"]
    assert rows == source
    assert pages["F"][0][1] == pages["F"][1][1] == pages["V"][10][1] == "op_1"
    assert pages["F"][5] == pages["O"][5]


def test_real_pairs_and_repeated_prompts():
    plan, tasks = r.prepare()
    assert len(plan["groups"]) == 14

    def lookup(task):
        return {(k, a): task.prompts[j] for j, (k, a) in task.jobs.items()}

    texts = lookup(tasks["one"])
    assert texts == lookup(tasks["two"])
    for k, meta in plan["groups"].items():
        assert meta["ranks"] == [1] and len(meta["services"]) == 1
        cleaned = []
        for a in "OFUV":
            prefix, body = texts[k, a].rsplit("\n", 1)
            assert "展示顺序不代表排名" in prefix
            data = json.loads(body)
            seq = data["分界后累计秒数"]["60"]["trace"]
            if a in "UV":
                seq[0], seq[10] = seq[10], seq[0]
            if a in "FV":
                assert seq[0][1] == meta["alias"]
                seq[0][1] = cleaned[0][1]["分界后累计秒数"]["60"]["trace"][0][1]
            assert seq[0][1].startswith("find ts.")
            cleaned.append((prefix, data))
        assert cleaned == [cleaned[0]] * 4


def test_reject_unknown_stage(tmp_path):
    with pytest.raises(ValueError):
        r.play(tmp_path, stage="unknown")

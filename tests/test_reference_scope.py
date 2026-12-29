from collections import Counter
from copy import deepcopy

import pytest

from scripts import reference_scope as r


def fixture(case):
    cpu, net = r.CASES[case]
    return {
        "rules": {"unchanged": True},
        "targets": [cpu, net],
        "answers": {"A": "a", "B": "b"},
        "truth": {
            "object": {"name": cpu},
            "mechanism": "cpu",
            "decidable": True,
            "explanation": "CPU。网络没有问题。",
            "also": [
                {
                    "object": {"name": net},
                    "mechanism": "network",
                    "decidable": case == "FL08",
                }
            ],
        },
    }


def judge(case):
    def cause(i, position, mechanism):
        return {
            "target": r.CASES[case][i],
            "position": position,
            "mechanism": mechanism,
            "quote": "private",
            "why": "private",
        }

    return {
        "A": {
            "causes": [cause(0, "对", "对"), cause(1, "没定", "-")],
            "extras": [],
            "note": "",
        },
        "B": {
            "causes": [cause(0, "对", "对"), cause(1, "对", "如实未定")],
            "extras": [
                {"target": "other", "kind": "其他", "quote": "...", "why": "..."}
            ],
            "note": "",
        },
    }


KEYS = [k for pair in r.schedule() for k in pair]


def test_counterbalanced_blocks():
    assert len(KEYS) == 16 == len({tuple(sorted(k.items())) for k in KEYS})
    for a, b in r.schedule():
        assert a["scope"] + b["scope"] == 1 and a["swap"] == b["swap"]
    for case in r.CASES:
        prompts = Counter(
            r.prompt(k, fixture(case), "intro") for k in KEYS if k["case"] == case
        )
        assert len(prompts) == 4 and set(prompts.values()) == {2}


@pytest.mark.parametrize("key", KEYS)
def test_one_change_and_inverse_mapping(key):
    original = fixture(key["case"])
    expected = deepcopy(original)
    if key["swap"]:
        expected["answers"] = {"A": "b", "B": "a"}
    if key["scope"]:
        expected["truth"]["explanation"] = (
            "CPU。网络没有问题（仅指" + original["targets"][0] + "自身）。"
        )
    assert r.variant(key, original) == expected
    assert original == fixture(key["case"])
    result = r.project(key, original, judge(key["case"]))
    assert result["answers"]["AB"[key["swap"]]]["network"] == ["没定", "-"]
    assert result["answers"]["BA"[key["swap"]]]["extras"] == 1
    assert "private" not in r.h.encode(result)


@pytest.mark.parametrize(
    "field",
    [
        "name",
        "mechanism",
        "decidable",
        "wording",
        "wrong_cause",
        "label",
        "binary",
        "repeat",
    ],
)
def test_reject_drift(field):
    key = KEYS[0].copy()
    base = fixture(key["case"])
    report = judge(key["case"])
    if field == "name":
        base["targets"].reverse()
    elif field == "mechanism":
        base["truth"]["mechanism"] = "app"
    elif field == "decidable":
        base["truth"]["also"][0]["decidable"] = True
    elif field == "wording":
        base["truth"]["explanation"] = "changed"
    elif field == "wrong_cause":
        report["B"]["causes"].reverse()
    elif field == "label":
        report["A"]["causes"][1]["mechanism"] = "对"
    elif field == "binary":
        key["scope"] = True
    elif field == "repeat":
        key["repeat"] = 3
    with pytest.raises(ValueError):
        r.project(key, base, report)

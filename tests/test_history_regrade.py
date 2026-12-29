import json

import pytest

from scripts import history_regrade as g
from triage.lifecycle import load_boutique_v4


def packet(case):
    text = g.prompt(case, "模拟答卷")
    assert text.startswith(g.INSTRUCTIONS)
    return json.loads(text[len(g.INSTRUCTIONS) :])


def fake(case):
    return {
        "causes": [
            {
                "target": name,
                "position": "对",
                "mechanism": "对",
                "quote": "片段",
                "why": "原因",
            }
            for name in packet(case)["targets"]
        ],
        "extras": [],
        "note": "",
    }


def test_anonymous_single_answer_and_original_rules_for_all_development_cases():
    rule = g.h.get(g.RULES)
    cases = [r for r in load_boutique_v4() if r["id"].startswith(("FL", "FV"))]
    assert len(cases) == 18
    for row in cases:
        case = row["id"]
        truth = row["answer"]
        data = packet(case)
        assert data == {
            "answer": "模拟答卷",
            "rules": {k: rule[k] for k in ("how", "per_cause", "per_run")},
            "targets": [a["object"]["name"] for a in [truth, *truth.get("also", [])]],
            "truth": truth,
        }
        assert g.inspect(case, fake(case)) == {
            "causes": [["对", "对"]] * len(data["targets"]),
            "extra": 0,
            "success": True,
            "strict": True,
        }
    text = g.prompt("FL01", "gpt-6.2-sol 和 Astra 的模拟答卷")
    assert (
        json.loads(text[len(g.INSTRUCTIONS) :])["answer"]
        == "[匿名] 和 [匿名] 的模拟答卷"
    )


@pytest.mark.parametrize("case", ["FT01", "FT16", "FL00", "FV09", "FL01-r1", ""])
def test_refuse_test_and_unknown_cases(case):
    with pytest.raises(ValueError):
        g.prompt(case, "模拟答卷")
    with pytest.raises(ValueError):
        g.inspect(case, fake("FL01"))


@pytest.mark.parametrize("text", ["", "  ", "FL01-r1", "grades_final"])
def test_no_empty_or_labelled_input(text):
    with pytest.raises(ValueError):
        g.prompt("FV01", text)


@pytest.mark.parametrize(
    ("case", "index", "ok"),
    [("FL01", 0, False), ("FL03", 0, True), ("FL04", 0, False), ("FL04", 1, True)],
)
def test_honest_unknown_only_gets_regular_credit_on_undecidable_cause(case, index, ok):
    data = fake(case)
    data["causes"][index]["mechanism"] = "如实未定"
    out = g.inspect(case, data)
    assert out["success"] is ok and out["strict"] is False
    assert out["causes"][index] == ["对", "如实未定"]


@pytest.mark.parametrize(
    "position,mechanism", [("没定", "-"), ("错", "-"), ("对", "错"), ("对", "没定")]
)
def test_every_cause_must_pass(position, mechanism):
    data = fake("FV02")
    data["causes"][1].update(position=position, mechanism=mechanism)
    assert g.inspect("FV02", data) == {
        "causes": [["对", "对"], [position, mechanism]],
        "extra": 0,
        "success": False,
        "strict": False,
    }


def test_count_all_extras_and_strip_private_text():
    data = fake("FL03")
    data["extras"] = [
        {"target": "对象", "kind": kind, "quote": "原句", "why": "说明"}
        for kind in ("无害改动", "日志容器")
    ]
    data["note"] = "正文"
    assert g.inspect("FL03", data) == {
        "causes": [["对", "对"]],
        "extra": 2,
        "success": False,
        "strict": False,
    }


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.pop("note"),
        lambda d: d.update(note=1),
        lambda d: d.update(extra=0),
        lambda d: d["causes"].reverse(),
        lambda d: d["causes"].pop(),
        lambda d: d["causes"][0].update(target="其他"),
        lambda d: d["causes"][0].update(position="没定"),
        lambda d: d["causes"][0].update(mechanism="-"),
        lambda d: d["causes"][1].update(mechanism="不明"),
        lambda d: d["causes"][1].update(quote=None),
        lambda d: d["causes"][1].pop("why"),
        lambda d: d.update(extras={}),
        lambda d: d["extras"].append(
            {"target": "a", "kind": "?", "why": "a", "quote": "a"}
        ),
    ],
)
def test_reject_invalid_shape_enums_and_target_order(mutate):
    data = fake("FL04")
    mutate(data)
    with pytest.raises(ValueError):
        g.inspect("FL04", data)

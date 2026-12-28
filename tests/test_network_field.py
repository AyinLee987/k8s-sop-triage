import csv
import json

import pytest

from scripts import network_field_eval as e
from scripts import network_field_trial as t


def report(primary="primary"):
    data = {
        "root_causes": [
            {
                "role": primary,
                "object": "boutique/Service/cartservice",
                "cause": '服务端入口前发生等待，备注 "object": "frontend" 保留原样。',
                "confidence": "high",
            },
            {
                "role": "secondary",
                "object": "boutique/Service/cartservice",
                "confidence": "high",
            },
        ],
        "explanation": "保留其他位置和置信度。",
    }
    fence = chr(96) * 3
    return (
        "排查报告引用了原服务名称。\r\n"
        + fence
        + "json\r\n"
        + json.dumps(data, ensure_ascii=False, indent=2).replace("\n", "\r\n")
        + "\r\n"
        + fence
        + "\r\n"
    )


def test_published_votes_are_reproducible():
    with (e.DOCS / "NETWORK_FIELD_VOTES.csv").open(
        encoding="utf8", newline=""
    ) as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == len({(r["case"], r["author"]) for r in rows}) == 12
    for r in rows:
        assert (
            e.effect(*(r[v + "_position"].split("|") for v in e.VALUES)) == r["effect"]
        )
        for v in e.VALUES:
            for pos, mech in zip(
                r[v + "_position"].split("|"),
                r[v + "_mechanism"].split("|"),
                strict=True,
            ):
                assert (pos == "对") == (mech != "-")
    assert e.summarize(rows)["main"] == {"same": 10, "loss": 2}
    assert e.summarize(rows)["versus_old"] == [12, 12]


def test_single_field_preserves_whitespace_and_escaped_values():
    text = report()
    assert t.transform(text, "original") == text
    for field, source in [
        ("object", "boutique/Service/cartservice"),
        ("confidence", "high"),
    ]:
        masked = t.transform(text, field)
        assert masked == text.replace('"' + source + '"', '"' + t.MASK + '"', 1)
        assert masked.count(t.MASK) == 1
        with pytest.raises(ValueError):
            t.transform(masked, "original")


def test_only_primary_and_known_intervention():
    with pytest.raises(ValueError):
        t.transform(report("secondary"), "object")
    with pytest.raises(ValueError):
        t.transform(report(), "cause")
    with pytest.raises(ValueError):
        t.transform(report() + "trailing", "confidence")


def test_independent_repeat_order_does_not_change_prompt():
    complete = {
        (c, w, v): c + w + v
        for c in t.CASES
        for w in ("sol", "astra")
        for v in t.VERSIONS
    }
    a, b = t.schedule(complete)["batches"]
    assert len(a) == len(b) == 36
    assert a != b and sorted(a) == sorted(b)
    assert t.schedule(complete) == t.schedule(complete)
    with pytest.raises(ValueError):
        t.schedule({})


def test_source_attribution():
    text = t.transform(report(), "object")
    assert e.source(text, "排查报告引用了原服务名称") == "text"
    assert e.source(text, "服务端入口前发生等待") == "json"
    assert e.source(text, t.MASK) == "invalid"
    assert e.source(text, "无从在原文中找到的错误引用") == "invalid"


@pytest.mark.parametrize(
    ("before", "control", "hidden", "target"),
    [
        (["对"] * 2, ["对"] * 2, ["没定"] * 2, "loss"),
        (["没定"] * 2, ["没定"] * 2, ["对"] * 2, "gain"),
        (["没定"] * 2, ["没定"] * 2, ["错"] * 2, "noncredit_change"),
        (["错"] * 2, ["错"] * 2, ["错"] * 2, "same"),
        (["对"] * 2, ["没定"] * 2, ["没定"] * 2, "control_shift"),
        (["对"] * 2, ["对"] * 2, ["对", "没定"], "unstable"),
        (["对"] * 2, ["对"] * 2, ["无效", "对"], "incomplete"),
        (["对"] * 2, ["对"] * 2, ["无法评分"] * 2, "incomplete"),
    ],
)
def test_repeated_transitions(before, control, hidden, target):
    assert e.effect(before, control, hidden) == target


def test_position_first_mechanism_conditional():
    packet = {
        "answer": report(),
        "truth": {"mechanism": "cpu", "also": [{"mechanism": "network"}]},
        "targets": ["frontend", "cartservice"],
    }
    prompt = t.JUDGE + "\n" + json.dumps(packet, ensure_ascii=False)
    item = {
        "target": "cartservice",
        "position": "没定",
        "mechanism": "-",
        "quote": "服务端入口前发生等待",
    }

    def check(**changes):
        return e.check(
            prompt, {"causes": [{"target": "frontend"}, {**item, **changes}]}
        )["position"]

    assert check() == "没定"
    assert check(target="paymentservice") == "无效"
    assert check(quote="不存在的文本不能作为依据") == "无效"
    assert check(mechanism="对") == "无效"
    assert check(position="对", mechanism="如实未定") == "对"
    assert check(position="对") == "无效"
    assert check(position="无法评分") == "无法评分"
    assert e.check(prompt, None)["position"] == "无效"


def test_missing_votes_and_unscorable_not_counted_as_flips():
    book = {("A", "sol"): {"target": "x", "position": "没定"}}
    prior = {("A", "sol"): "none"}
    votes = {
        ("A", "sol", v, r): {
            "target": "x",
            "position": "对",
            "mechanism": "对",
            "source": "text",
        }
        for v in e.VALUES
        for r in (1, 2)
    }
    votes["A", "sol", "object", 1].update(
        position="无效", mechanism="-", source="invalid"
    )
    results = e.summarize(e.collapse(votes, book, prior))
    assert results["main"] == {"incomplete": 1}
    assert (
        results["object"]["complete"] == 0 and results["object"]["within_disagree"] == 0
    )
    votes.pop(("A", "sol", "object", 1))
    with pytest.raises(ValueError):
        e.collapse(votes, book, prior)

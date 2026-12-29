"""Synthetic only. No live sessions, grades or private reports."""

from itertools import product

import pytest

from scripts import symptom_review as review

PAPER = {
    "ticket": "入口。用户反馈：今天商城页面明显变慢。\n监控记录了下单失败。",
    "answer": "完整报告和清单",
    "list": [
        {"role": "primary", "explains": "邮件投递失败。"},
        {"role": "secondary", "explains": "当期，确实增加页面等待。"},
        {"role": "secondary", "explains": "仅解释一次下单失败。"},
    ],
}
KEEP = {
    "index": 2,
    "target_quote": "商城页面明显变慢",
    "impact_quote": "确实增加页面等待",
    "period": "current",
    "link": "target",
    "move": False,
}
MOVE = dict(KEEP, index=3, impact_quote="一次下单失败", link="different", move=True)


def test_same_full_packet_with_one_scope_change():
    a, b, c = (review.packet(PAPER, arm) for arm in "ABC")
    assert a == review.t.edit.prompt(PAPER, [], "A")
    assert b == a.replace(
        review.t.edit.REQUEST, review.t.edit.REQUEST + review.form.RULE, 1
    )
    assert review.REQUEST in c and review.form.RULE in c
    assert c.splitlines()[-1] == a.splitlines()[-1]
    for arm in "AB":
        assert review.evaluate(PAPER, arm, {"move": []}) == {"move": [], "quotes": []}
        with pytest.raises(ValueError):
            review.evaluate(PAPER, arm, {"move": [1]})


def test_offsets_are_relative_to_symptom_and_each_explanation():
    marks = review.evaluate(PAPER, "C", {"items": [KEEP, MOVE]})
    assert marks == {
        "move": [3],
        "quotes": [
            [2, [2, 10], [3, 11], "current", "target"],
            [3, [2, 10], [3, 9], "current", "different"],
        ],
    }
    quiet = review.evaluate(PAPER, "C", {"items": [KEEP, dict(MOVE, move=False)]})
    assert quiet == {"move": [], "quotes": marks["quotes"]}


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [KEEP],
        [MOVE, KEEP],
        [KEEP, KEEP],
        [KEEP, MOVE, MOVE],
        [KEEP, None],
        [dict(KEEP, index=1), MOVE],
        [dict(KEEP, index=2.0), MOVE],
        [dict(KEEP, move=1), MOVE],
        [dict(KEEP, link="unknown"), MOVE],
        [dict(KEEP, period="future"), MOVE],
        [dict(KEEP, extra=1), MOVE],
        [dict(KEEP, target_quote="监控记录了下单失败"), MOVE],
        [dict(KEEP, impact_quote=MOVE["impact_quote"]), MOVE],
        [dict(KEEP, impact_quote="增加页面"), MOVE],
        [dict(KEEP, impact_quote=None), MOVE],
    ],
)
def test_reject_entire_mapping_on_any_invalid_row(rows):
    with pytest.raises(ValueError):
        review.evaluate(PAPER, "C", {"items": rows})


def test_ambiguous_source_is_not_a_valid_quote():
    repeated = dict(
        PAPER, ticket=PAPER["ticket"].replace("变慢。", "变慢。商城页面明显变慢。")
    )
    with pytest.raises(ValueError):
        review.mapped(repeated, {"items": [KEEP, MOVE]})


def test_plan_has_two_balanced_triples_per_actionable_report():
    eligible = {"b": [2], "c": [], "a": [2, 3]}
    jobs = review.plan(eligible)
    assert jobs == review.plan(dict(reversed(eligible.items())))
    assert sorted(map(tuple, jobs.values())) == sorted(product("ab", "ABC", [1, 2]))
    rows = list(jobs.values())
    for i in range(0, len(rows), 3):
        assert len({(s, rep) for s, _, rep in rows[i : i + 3]}) == 1

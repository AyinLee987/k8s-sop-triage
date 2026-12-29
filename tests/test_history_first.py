import json

import pytest

from scripts import history_first as first
from scripts.holmes_pilot import FORMAT_V4

BODY = "目录切换为次要原因"
CAUSE = "切换引起请求失败已结束"
PAPER = {
    "ticket": "before" + FORMAT_V4 + "after",
    "body": "说明：" + BODY + "。",
    "list": [
        {"cause": CAUSE, "evidence": [CAUSE]},
        {"role": "secondary", "evidence": [3, None, {"why": "此前" + CAUSE}]},
    ],
}


def alert(section="body", index=0, quote=BODY):
    return {
        "section": section,
        "index": index,
        "quote": quote,
        "phenomenon": "切换",
        "why": "已结束",
    }


def test_body_frozen_before_paired_list_and_both():
    plan = first.design()
    slots = {f"{i:02}" for i in range(1, 37)}
    assert plan == first.design()
    assert list(plan) == [f"{i:03}" for i in range(1, 217)]
    jobs = list(plan.values())
    for r in (1, 2):
        offset = (r - 1) * 36
        assert set(jobs[offset : offset + 36]) == {(s, "body", r) for s in slots}
        start = 72 * r
        paired = jobs[start : start + 72]
        assert {s for s, _, _ in paired[::2]} == slots
        for a, b in zip(paired[::2], paired[1::2], strict=True):
            assert {a, b} == {(a[0], arm, r) for arm in ("list", "both")}


@pytest.mark.parametrize("arm", ["body", "list", "both"])
def test_prompt_shows_only_selected_sections(arm):
    expected = {"工单": "beforeafter"}
    if arm != "list":
        expected["正文"] = PAPER["body"]
    if arm != "body":
        expected["根因表"] = PAPER["list"]
    assert (
        json.loads(first.prompt(PAPER, arm).removeprefix(first.REQUEST + "\n"))
        == expected
    )


@pytest.mark.parametrize("ticket", ["missing", FORMAT_V4 * 2])
def test_requires_one_template(ticket):
    with pytest.raises(ValueError):
        first.prompt({**PAPER, "ticket": ticket}, "body")


def test_positions_follow_input_order_and_count_only_string_values():
    assert list(first.values(PAPER["list"])) == [
        CAUSE,
        CAUSE,
        "secondary",
        "此前" + CAUSE,
    ]
    alerts = [alert("list", 2, CAUSE), alert(), alert("list", 1, CAUSE)]
    assert first.inspect(PAPER, "both", {"alerts": alerts}) == [
        ["list", 2, [1, 2, 2 + len(CAUSE)]],
        ["body", 0, [3, 3 + len(BODY)]],
        ["list", 1, None],
    ]
    assert first.inspect(PAPER, "both", {"alerts": []}) == []


@pytest.mark.parametrize(
    ("arm", "item"),
    [
        ("list", alert()),
        ("body", alert("list", 2, CAUSE)),
        ("both", alert(index=1)),
        ("both", alert("list", 0, CAUSE)),
        ("both", alert("list", 3, CAUSE)),
        ("both", alert(quote=BODY[:-1] + "错")),
        ("both", alert(quote="目录切换")),
    ],
)
def test_unlocatable_alert_is_retained_without_a_position(arm, item):
    assert first.inspect(PAPER, arm, {"alerts": [item]}) == [
        [item["section"], item["index"], None]
    ]


def test_repeated_quotes_are_ambiguous_even_within_one_value():
    paper = {"body": BODY * 2, "list": [{"cause": CAUSE * 2}]}
    assert first.inspect(
        paper, "both", {"alerts": [alert(), alert("list", 1, CAUSE)]}
    ) == [["body", 0, None], ["list", 1, None]]


@pytest.mark.parametrize(
    "result",
    [
        {},
        {"alerts": {}},
        {"alerts": [{}]},
        {"alerts": [alert(index=False)]},
        {"alerts": [alert("ticket")]},
        {"alerts": [{**alert(), "why": " "}]},
    ],
)
def test_malformed_input_rejected(result):
    with pytest.raises(ValueError):
        first.inspect(PAPER, "both", result)

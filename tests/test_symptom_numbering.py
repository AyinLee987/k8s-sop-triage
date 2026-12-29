"""R237. Synthetic report copies only, including ambiguous Chinese text spans."""

from copy import deepcopy

import pytest

from scripts import symptom_numbering as numbering
from scripts import symptom_review as review


@pytest.fixture
def sample():
    paper = {
        "ticket": "工单。用户反馈：商城页面明显变慢。\n监控还记录到下单失败。",
        "list": [
            {"role": "primary", "explains": "目录查询额外等待。"},
            {"role": "secondary", "explains": "当期前端限流延长等待。"},
            {"role": "secondary", "explains": "之前有一次购物车报错。"},
        ],
    }
    first = {
        "index": 1,
        "target_quote": "商城页面明显变慢",
        "impact_quote": "前端限流延长等待",
        "period": "current",
        "link": "target",
        "move": False,
    }
    second = dict(
        first,
        index=2,
        impact_quote="一次购物车报错",
        period="prior",
        link="none",
        move=True,
    )
    return paper, {"items": [first, second]}


@pytest.mark.parametrize("method", ["P", "Q"])
def test_h22_shape_retain_two_and_move_three_without_changing_input(sample, method):
    paper, answer = sample
    original = deepcopy(sample)
    corrected = {
        "items": [dict(row, index=i) for i, row in enumerate(answer["items"], 2)]
    }
    expected = review.mapped(paper, corrected)
    assert expected["move"] == [3]
    assert numbering.repair(paper, answer, method) == expected
    assert sample == original
    with pytest.raises(ValueError):
        numbering.repair(paper, corrected, method)


@pytest.mark.parametrize("method", ["P", "Q"])
def test_primary_only_report_is_not_a_repair_opportunity(sample, method):
    paper, _ = sample
    paper["list"] = paper["list"][:1]
    with pytest.raises(ValueError):
        numbering.repair(paper, {"items": []}, method)


def test_unknown_method_does_not_fall_back_to_positional_repair(sample):
    with pytest.raises(ValueError):
        numbering.repair(*sample, "unknown")


@pytest.mark.parametrize("method", ["P", "Q"])
@pytest.mark.parametrize(
    "indices", [[], [1], [1, 2, 3], [1, 1], [2, 1], [1, 3], [0, 1], [True, 2], [1, 2.0]]
)
def test_repair_requires_a_complete_one_based_secondary_sequence(
    sample, method, indices
):
    paper, answer = sample
    rows = [
        dict(answer["items"][i % 2], index=index) for i, index in enumerate(indices)
    ]
    with pytest.raises(ValueError):
        numbering.repair(paper, {"items": rows}, method)


@pytest.mark.parametrize("method", ["P", "Q"])
def test_intervening_primary_invalidates_the_source_sequence(sample, method):
    paper, answer = sample
    paper["list"].insert(2, dict(paper["list"][0]))
    with pytest.raises(ValueError):
        numbering.repair(paper, answer, method)


@pytest.mark.parametrize("method", ["P", "Q"])
@pytest.mark.parametrize(
    "change",
    [
        {"impact_quote": "前端限流延长等待"},
        {"target_quote": "监控还记录到下单失败"},
        {"move": 1},
        {"period": "later"},
        {"link": "unknown"},
        {"extra": False},
    ],
)
def test_bad_second_row_cancels_whole_mapping(sample, method, change):
    paper, answer = sample
    answer["items"][1].update(change)
    with pytest.raises(ValueError):
        numbering.repair(paper, answer, method)


@pytest.mark.parametrize("method", ["P", "Q"])
@pytest.mark.parametrize("field", ["target_quote", "impact_quote"])
def test_nonoverlapping_repetition_already_fails_original_check(sample, method, field):
    paper, answer = sample
    if field == "target_quote":
        paper["ticket"] = "用户反馈：商城页面明显变慢，商城页面明显变慢。"
    else:
        paper["list"][2]["explains"] += "一次购物车报错。"
    with pytest.raises(ValueError):
        numbering.repair(paper, answer, method)


@pytest.mark.parametrize("other", [0, 2])
def test_q_rejects_impact_also_found_in_a_different_entry(sample, other):
    paper, answer = sample
    paper["list"][other]["explains"] += "前端限流延长等待。"
    assert numbering.repair(paper, answer, "P")["move"] == [3]
    with pytest.raises(ValueError):
        numbering.repair(paper, answer, "Q")


def test_recovery_is_not_credit_for_an_unresolved_cause():
    result = numbering.check()
    assert result["P"] == result["Q"]
    row = result["Q"]
    assert len(row["recovered"]) == 6
    assert row["all_correct"] == 5
    assert row["recovered"]["016"]["unknown"] == [2]
    assert row["outcomes"]["C2"]["invalid"] == ["H07"]
    for a in ("C1", "C2"):
        assert row["outcomes"][a]["positions"]["real"] == {"kept": 6}
        for reading in row["reads"]["N"]:
            assert reading[a]["success"]["now"] == 6 and not reading[a]["absent"]


def test_recovery_may_not_override_an_accepted_session():
    with pytest.raises(ValueError):
        numbering.restored(
            {"003": {"move": [], "quotes": [[2, [0, 6], [0, 5], "current", "target"]]}}
        )


@pytest.mark.parametrize("field", ["target_quote", "impact_quote"])
def test_q_finds_overlapping_copies_missed_by_plain_count(sample, field):
    paper, answer = sample
    quote = "等待等待等待"
    text = "等待" + quote
    assert text.count(quote) == 1 and text.find(quote, 1) == 2
    if field == "target_quote":
        paper["ticket"] = "用户反馈：" + text
        for row in answer["items"]:
            row[field] = quote
    else:
        paper["list"][1]["explains"] = text
        answer["items"][0][field] = quote
    assert numbering.repair(paper, answer, "P")["move"] == [3]
    with pytest.raises(ValueError):
        numbering.repair(paper, answer, "Q")

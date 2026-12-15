"""Synthetic quote mutations that could silently merge two report items."""

import json

import pytest

from triage.diagnosis_draft import suggest

FENCE = chr(96) * 3


def report(*items):
    return {
        "root_causes": [],
        "not_causes": [],
        "unexplained": list(items),
        "explanation": "离线合成",
    }


def fenced(data):
    return FENCE + "json\n" + json.dumps(data, ensure_ascii=False) + "\n" + FENCE


def broken(data):
    return fenced(data).replace(r"\"", '"')


@pytest.mark.parametrize(
    "joiner",
    [
        "或",
        "和",
        "还是",
        "以及",
        "跟",
        "同",
        "或是",
        "或者",
        "或者是",
        "与",
        "及",
        "且",
        "抑或",
        "亦或",
        "并且",
        "同时",
        "而且",
        "还有",
        "and",
        "or",
        "and/or",
        "AND / OR",
        "OR/AND",
        "Or",
        "Nor",
        "XOR",
        "vs.",
        "as well as",
        "a n d",
        "A-N-D",
        "或 者",
        "、",
        "/",
        "／",
        "用斜线",
        "和/或",
        "甲/乙",
        "两项/三项",
        "first / second",
        "a/b/c",
        "first / second / third v2",
    ],
)
def test_connective_between_separate_list_items_never_becomes_a_quoted_term(joiner):
    original = fenced(report("调用超时", "连接失败"))
    for gap in ("", " ", "\t"):
        mutated = original.replace('", "', f'"{gap}{joiner}{gap}"')
        assert mutated != original
        assert suggest(mutated) is None


@pytest.mark.parametrize("field", ["object", "why", "explanation"])
def test_the_guard_does_not_depend_on_a_specific_field(field):
    data = report()
    data["not_causes"] = [{"object": "目标", "why": "理由"}]
    target = data if field == "explanation" else data["not_causes"][0]
    target[field] = '第一项"或者"第二项'
    assert suggest(broken(data)) is None


@pytest.mark.parametrize("position", range(4))
def test_one_ambiguous_pair_invalidates_all_edits_including_earlier_ones(position):
    items = ['显示"内部短语"标识'] * 4
    items[position] = '故障甲"and/or"故障乙'
    assert suggest(broken(report(*items))) is None


@pytest.mark.parametrize(
    "term",
    [
        "超时",
        "内部符号",
        "error",
        "random",
        "archive / storage v2",
        "设备 v3 / 备份",
        "模块 v2 / 模块 v3 / 旧版",
    ],
)
def test_ordinary_terms_round_trip_even_if_they_contain_connector_substrings(term):
    data = dict(report(), explanation=f'标出"{term}"文字')
    text = broken(data)
    note = suggest(text)
    assert note["kind"] == "embedded_quotes"
    assert len(note["changes"]) == 2
    for change in reversed(note["changes"]):
        offset = change["offset"]
        text = text[:offset] + change["new"] + text[offset + 1 :]
    assert text == fenced(data)


def test_already_escaped_conjunctions_do_not_block_an_independent_repair():
    text = fenced(dict(report('这里的"和"已转义'), explanation='标出"详细术语"文字'))
    assert suggest(text) is None
    mixed = text.replace(r"\"详细术语\"", '"详细术语"')
    assert len(suggest(mixed)["changes"]) == 2


@pytest.mark.parametrize("phrase", ["未收入词表的连接词", "Part 5", "remark", "名称 2 / 字段 3"])
def test_list_only_edit_has_an_equally_valid_split_for_any_language(phrase):
    assert suggest(broken(report(f'甲项"{phrase}"乙项'))) is None


def test_independent_scalar_edit_preserves_alternate_list_boundaries():
    from triage.diagnosis_draft import markdown

    data = dict(report('甲项"特殊分隔词"乙项', '前项"extra"后项'), explanation='标出"字段"名称')
    note = suggest(broken(data))
    assert note["alternative_splits"] == [1, 2]
    assert "第 1、2 对" in markdown(note)
    assert "特殊分隔词" not in markdown(note)

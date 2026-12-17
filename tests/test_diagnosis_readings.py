"""A reversible punctuation guess and a structurally unique interpretation are different facts."""

import json
from copy import deepcopy
from itertools import product

import pytest
from test_diagnosis_draft import SUFFIX, answer, broken, early, example

from scripts import decision_previews as cli
from scripts import diagnosis_readings_trial as trial
from triage import decision_previews, diagnosis_draft, diagnosis_readings, holmes_io


def _original():
    data = example()
    data["unexplained"] = []
    return data


def _check(text):
    before = holmes_io.diagnosis_block(text)
    info = diagnosis_readings.summarize(text)
    assert holmes_io.diagnosis_block(text) == before
    if info:
        assert before[1] != "complete"
        for marker in ("private", "frontend", "cartservice", "DSML", "外文引号", "原始文本", "sha256"):
            assert marker not in repr(info)
    return info


@pytest.mark.parametrize("tail", ["", "\n" + SUFFIX, SUFFIX])
@pytest.mark.parametrize("kind", ["scalar", "close"])
def test_trailer_never_disappears_from_whole_answer_check(tail, kind):
    body = broken(_original()) if kind == "scalar" else early()
    text = answer(body) + tail
    assert _check(text) == {"bodies": 1, "whole_answers": int(not tail), "varying_lists": []}


@pytest.mark.parametrize("names", [a for n in range(4) for a in product(("unexplained", "evidence"), repeat=n)])
@pytest.mark.parametrize("trailer", [False, True])
def test_all_simultaneous_splits_are_checked_against_the_actual_schema(names, trailer):
    data = _original()
    for i, name in enumerate(names):
        target = data["unexplained"] if name == "unexplained" else data["root_causes"][0]["evidence"]
        target.append(f'甲项"私有内容{i}"乙项')
    text = answer(broken(data)) + ("\n" + SUFFIX if trailer else "")
    expected = []
    for name, label, prior in [("unexplained", "unexplained", 0), ("evidence", "root_causes.0.evidence", 1)]:
        count = names.count(name)
        if count:
            expected.append({"field": label, "min_items": prior + count, "max_items": prior + count * 2})
    info = _check(text)
    assert info == {
        "bodies": 2 ** len(names),
        "whole_answers": 0 if trailer else 2 ** len(names),
        "varying_lists": expected,
    }
    assert "私有内容" not in repr(info)


def test_two_separators_inside_one_string_produce_four_valid_bodies():
    data = _original()
    data["unexplained"] = ['甲项"名称甲"乙项"名称乙"丙项']
    text = answer(broken(data))
    info = _check(text)
    assert info["bodies"] == info["whole_answers"] == 4
    assert info["varying_lists"] == [{"field": "unexplained", "min_items": 1, "max_items": 3}]


def test_second_cause_is_not_confused_with_first_or_a_top_level_list():
    data = _original()
    data["root_causes"].append(deepcopy(data["root_causes"][0]))
    data["root_causes"][1]["evidence"] = ['原始文本"或者之外"另外一项']
    text = answer(broken(data))
    assert _check(text)["varying_lists"] == [
        {"field": "root_causes.1.evidence", "min_items": 1, "max_items": 2}
    ]


@pytest.mark.parametrize("damage", ["unbroken", "withdraw", "extra", "array_only", "excess", "two", "blank"])
def test_no_new_draft_from_unapproved_input(damage):
    data = _original()
    if damage == "array_only":
        data["not_causes"] = []
        data["unexplained"] = ['第一"分隔项"第二']
    if damage == "excess":
        data["unexplained"] = ['第一"分隔项"第二'] * 4
    if damage == "extra":
        data["other"] = "private"
    text = answer(json.dumps(data, ensure_ascii=False) if damage == "unbroken" else broken(data))
    if damage == "withdraw":
        text += "\n撤回结论"
    if damage == "two":
        text += "\n" + text
    if damage == "blank":
        text = " "
    assert not diagnosis_draft.suggest(text)
    assert _check(text) is None


def test_mismatched_reconstruction_digest_never_credits_the_body(monkeypatch):
    text = answer(broken())
    note = diagnosis_draft.suggest(text)
    monkeypatch.setattr(diagnosis_draft, "suggest", lambda text: {**note, "body_sha256": "altered"})
    assert not _check(text)


def test_controlled_sibling_fault_reveals_two_misleading_previews():
    clean = _original()
    clean["unexplained"] = ["第一项", "第二项"]
    text = answer(json.dumps(clean, ensure_ascii=False))
    data = trial.study([text])
    assert data["strict_controls"] == data["affected_controls"] == 1
    assert data["damaged_separators"] == 4 and data["no_preview"] == 2
    for k in ("preview", "wrong_if_accept_all_escapes", "original_in_alternatives", "flagged_list_difference"):
        assert data[k] == 2
    assert not diagnosis_draft.suggest(text)


def test_preview_displays_only_the_field_and_count_range():
    original = {"role": "assistant", "content": answer(broken())}
    note = decision_previews.inspect([original])
    report = {
        "scope": "answer",
        "runs": 1,
        "turns": 1,
        "selected": 1,
        "tools": 0,
        "answers": 1,
        "both": 0,
        "wording_hint_only": 0,
        "reviews": [note],
    }
    text = cli.render(report)
    assert "`unexplained` 为 1 至 2 项" in text and "外文引号" not in text
    assert "整份答复可读的有 2 种" in text and "字段" in text
    assert holmes_io.diagnosis_block(original["content"])[1] == "malformed"

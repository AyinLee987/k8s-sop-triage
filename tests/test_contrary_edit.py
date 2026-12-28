"""Exercise bounded edits on synthetic decoded reports only."""

from copy import deepcopy

import pytest

from scripts.contrary_edit import field, revise


def _cause(name):
    return {
        "object": name,
        "role": "primary",
        "mechanism": "app",
        "confidence": "medium",
        "cause": "只能归于甲，耗时83ms。",
        "explains": "此前慢慢慢，当前待查。",
        "evidence": ["零丢包", "第2笔\n耗时83ms。"],
        "alternatives": [
            {"object": "甲", "why_not_ruled_out": "还须测量"},
            {"object": "乙", "why_not_ruled_out": "仍不能区分"},
        ],
    }


@pytest.fixture
def report():
    return {
        "root_causes": [_cause("甲"), _cause("乙")],
        "not_causes": [{"why": "保留"}],
    }


def _edit(**changes):
    return {
        "root": 0,
        "field": "cause",
        "before": "只能",
        "after": "可能",
        "reason": "尚待核实",
        **changes,
    }


def test_exact_fields_and_zero_based_indices(report):
    cause = report["root_causes"][0]
    for key in ("cause", "explains"):
        assert field(cause, key) == (cause, key)
    for i in (0, 1):
        assert field(cause, f"evidence.{i}") == (cause["evidence"], i)
        assert field(cause, f"alternatives.{i}.why_not_ruled_out") == (
            cause["alternatives"][i],
            "why_not_ruled_out",
        )


@pytest.mark.parametrize(
    "path",
    [
        "object",
        "role",
        "confidence",
        "mechanism",
        "not_causes.0.why",
        "evidence",
        "evidence.2",
        "evidence.-1",
        "evidence.01",
        "evidence[1]",
        "alternatives.1.object",
        "alternatives.0.why_not_ruled_out\n",
        "alternatives.-1.why_not_ruled_out",
        "alternatives.01.why_not_ruled_out",
        "alternatives.2.why_not_ruled_out",
    ],
)
def test_protected_and_malformed_paths(report, path):
    with pytest.raises(ValueError, match="protected field"):
        field(report["root_causes"][0], path)


def test_three_scoped_replacements_preserve_everything_else(report):
    original = deepcopy(report)
    edits = [
        _edit(),
        _edit(root=1, field="evidence.1", before="第2笔\n", after="第2笔样本\n"),
        _edit(
            root=1, field="alternatives.1.why_not_ruled_out", before="仍", after="暂时"
        ),
    ]
    expected = deepcopy(report)
    first, second = expected["root_causes"]
    first["cause"] = "可能归于甲，耗时83ms。"
    second["evidence"][1] = "第2笔样本\n耗时83ms。"
    second["alternatives"][1]["why_not_ruled_out"] = "暂时不能区分"
    assert revise(report, edits) == expected
    assert report == original


def test_adjacent_edits_use_original_offsets_in_either_order(report):
    edits = [_edit(after="目前可能"), _edit(before="归于甲", after="涉及乙")]
    result = revise(report, edits)
    assert result["root_causes"][0]["cause"] == "目前可能涉及乙，耗时83ms。"
    assert revise(report, edits[::-1]) == result


def test_empty_edits_return_an_independent_copy(report):
    copy = revise(report, [])
    assert copy == report
    copy["root_causes"][0]["alternatives"].clear()
    assert len(report["root_causes"][0]["alternatives"]) == 2


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        _edit(extra=1),
        _edit(reason=" "),
        _edit(before=""),
        _edit(after=None),
        _edit(field=1),
        _edit(root=True),
        _edit(root=-1),
        _edit(root=2),
        _edit(root=1.0),
        _edit(root="0"),
        _edit(field="role"),
        _edit(after="只能"),
        _edit(before="不存在"),
        _edit(before="零丢包"),
        _edit(root=1, field="explains", before="慢慢"),
        _edit(),
        _edit(before="能归"),
        _edit(before="只能归于甲"),
    ],
)
def test_bad_second_edit_rejects_whole_batch(report, bad):
    original = deepcopy(report)
    with pytest.raises(ValueError):
        revise(report, [_edit(), bad])
    assert report == original


def test_late_no_effect_rejects_earlier_valid_changes(report):
    edits = [
        _edit(),
        _edit(root=1, before="只", after="只能"),
        _edit(root=1, before="能归", after="归"),
    ]
    original = deepcopy(report)
    with pytest.raises(ValueError, match="no effect"):
        revise(report, edits)
    assert report == original


def test_edit_count_and_decoded_character_limits(report):
    for invalid in (None, (_edit(),), [_edit()] * 4):
        with pytest.raises(ValueError, match="patch count"):
            revise(report, invalid)
    text = report["root_causes"][0]["cause"] = "甲" * 239 + "乙丙"
    replacement = "丁" * 240
    edit = _edit(before=text[:-1], after=replacement)
    assert revise(report, [edit])["root_causes"][0]["cause"] == replacement + "丙"
    for change in ({"before": text}, {"after": replacement + "甲"}):
        with pytest.raises(ValueError, match="unbound edit"):
            revise(report, [edit | change])

"""A structured zero refers to a single field. Judgments remain paired by original paper."""

import pytest

from scripts import report_window_zero_score as audit

q = audit.q
KEY = ["FL01", "original", 1]
ROWS = [{"key": KEY, "items": {"2": {"C": [0, 2, "hash"]}}}]
OK = {"causes": [["对", "对"]], "extra": 0, "success": True, "strict": True}
FAIL = {**OK, "extra": 1, "success": False, "strict": False}


def matched():
    return {
        "key": KEY,
        "listed": dict.fromkeys(audit.TRIALS, True),
        "marks": {"original": [FAIL, FAIL], "format": [FAIL, FAIL], "annex": [OK, OK]},
    }


def test_sensitivity_to_missing_and_format_rescue():
    z = matched()
    assert audit.votes(ROWS, [z])["new_vs_both"] == 1
    z["marks"]["format"][1] = OK
    assert audit.votes(ROWS, [z])["new_vs_both"] == 0
    z = matched()
    z["marks"]["annex"][1] = None
    data = audit.votes(ROWS, [z])
    assert data["annex"]["missing"] == 1
    assert data["new_vs_both"] == 0
    z = matched()
    z["listed"]["annex"] = False
    assert audit.votes(ROWS, [z])["new_vs_both"] == 0
    with pytest.raises(ValueError):
        audit.votes(ROWS, [z, z])
    with pytest.raises(ValueError):
        audit.votes(ROWS, [])


def test_sentence_fragment_is_kept_and_primary_is_never_moved():
    text = "对当前窗口 86 笔用户请求贡献均为 0。"
    assert q.detect(text, (86, 0))["C"]
    assert q.detect("出现一次错误，" + text, (86, 0))["C"] is None
    row = q.inspect(
        {
            "ticket": "无监控",
            "list": [
                {"role": "primary", "explains": text},
                {"role": "secondary", "explains": text},
            ],
        }
    )
    assert list(row["items"]) == ["2"]
    assert q.moves(row, "B") == [2]
    assert q.moves(row, "C") == []


def test_format_control_preserves_fields_and_edited_variant_preserves_evidence():
    items = [
        {"object": "s1", "role": "primary", "cause": "main", "explains": "one"},
        {
            "object": "s2",
            "role": "secondary",
            "cause": "reset",
            "explains": "past",
            "evidence": ["text"],
        },
    ]
    text = "intro\n\n```json\n" + q.h.encode({"root_causes": items}) + "\n```"
    formatted = q.reformat(text)
    assert formatted.startswith("intro\n\n")
    assert q.diagnosis_block(formatted) == q.diagnosis_block(text)
    assert q.h.encode({"root_causes": items}) in formatted
    after = q.edits.revised({"answer": text, "list": items}, [2])
    assert q.diagnosis_block(after)[0]["root_causes"] == [items[0]]
    assert '"evidence":["text"]' in after


def test_full_check():
    data = audit.check()
    stats = data["summary"]
    assert stats["legacy"]["A"] == stats["legacy"]["B"]
    assert stats["legacy"]["A"]["hits"] == [11, 0, 2]
    assert stats["legacy"]["C"]["reports"] == 0
    assert [stats["live"][k]["FL01"] for k in "ABC"] == [3, 7, 5]
    assert stats["treatment"]["new_vs_both"] == 5
    assert len(data["graded"]) == 5 and data["issues"] == {"": 30}

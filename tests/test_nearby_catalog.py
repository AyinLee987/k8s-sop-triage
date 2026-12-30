"""R321. Synthetic checks for exact, independently located citation overlap."""

import pytest

from scripts import nearby_catalog as catalog

FENCE = chr(96) * 3
BODY = "\r\n\t测试。重复句。  重复句。\r\n\r\n  目录端明确网络等待；有其余因素。"
TAIL = '{"root_causes":[{"reason":"仅清单中的明确归因"}]}'
REPORT = "\r\n".join((BODY, FENCE + "json", TAIL, FENCE, ""))


def mark(stance, text=None):
    scope = [stance]
    if text is not None:
        scope.extend([REPORT.index(text), len(text)])
    return {"scope": scope, "v4": None}


def test_repeated_sentences_and_multiline_quote_keep_original_offsets():
    first = mark("endpoint", "重复句。\r\n\r\n  目录端明确网络等待；")
    second = mark("endpoint", "目录端明确网络等待")
    row = catalog._paper("FL04", REPORT, [first, second])
    assert row == {
        "case": "FL04",
        "stance": "endpoint",
        "parts": [
            (0, 2, "测试。"),
            (0, 2, "重复句。"),
            (0, 2, "重复句。"),
            (0, 4, "目录端明确网络等待；"),
            (0, 4, "有其余因素。"),
        ],
        "quotes": [
            {"scope": "endpoint", "hits": [3, 4], "tail": False},
            {"scope": "endpoint", "hits": [4], "tail": False},
        ],
    }


def test_tail_is_not_a_body_hit_and_disagreement_is_preserved():
    first = mark("path", "仅清单中的明确归因")
    second = mark("possible", "有其余因素。")
    row = catalog._paper("FL09", REPORT, [first, second])
    assert row["stance"] == "disputed"
    assert row["quotes"] == [
        {"scope": "path", "hits": [], "tail": True},
        {"scope": "possible", "hits": [5], "tail": False},
    ]


@pytest.mark.parametrize(
    ("marks", "stance"),
    [
        ([None, mark("unverified")], "missing"),
        ([mark("unverified"), mark("absent")], "unverified"),
        ([mark("absent"), mark("absent")], "absent"),
    ],
)
def test_no_quote_is_not_a_tail(marks, stance):
    row = catalog._paper("FL04", REPORT, marks)
    assert row["stance"] == stance
    assert all(not q["hits"] and not q["tail"] for q in row["quotes"])


def test_missing_author_keeps_two_empty_slots():
    row = catalog._paper("FL09", None, [None, None])
    assert row["parts"] == [] and row["stance"] == "missing"
    assert row["quotes"] == [{"scope": "missing", "hits": [], "tail": False}] * 2


def test_nonunique_text_and_bad_positions_cannot_generate_hits():
    for invalid in (
        mark("path", "重复句。"),
        {"scope": ["uncertain", 0, len(REPORT) + 1], "v4": None},
        {"scope": ["absent", 1, 5], "v4": None},
    ):
        with pytest.raises(ValueError):
            catalog._paper("FL09", REPORT, [invalid, None])
    with pytest.raises(ValueError):
        catalog._intervals(REPORT, [(0, 4, "测试。")])

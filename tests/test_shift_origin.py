"""Test the separation between a visible clue and a public assertion."""

import json

import pytest

from scripts import shift_origin as m


def history():
    lines = ["..."] * 114
    lines[78] = "若逐个查商品"
    lines[113] = json.dumps(
        {
            "root_causes": [
                {
                    "alternatives": [
                        {"why_not_ruled_out": "rec 若只用一次批量 ListProducts"}
                    ]
                }
            ],
            "not_causes": [{"why": "GetProduct 的 5 次查询"}],
            "unexplained": [m.SOURCE],
        }
    )
    notes = ["hello", "reading", *([""] * 16), "\n".join(lines)]
    return [
        {
            "role": "assistant",
            "content": s,
            "tool_calls": [
                {"function": {"name": "read"}}
                for _ in range(2 if i < 17 else 1 if i == 17 else 0)
            ],
        }
        for i, s in enumerate(notes)
    ]


def test_first_possible_check_precedes_first_assertion(monkeypatch):
    clues = {"decision": 8, "source_tag": "ref", "image": {}, "lists": {}}
    monkeypatch.setattr(
        m, "context", lambda before: clues if len(before) == 7 else None
    )
    result = m.origin(history())
    assert result["available_from"] == 8
    assert result["reviewed_submission"] == 19
    assert result["prior_calls"] == 35


@pytest.mark.parametrize("changed", ["prose", "earlier", "unavailable", "final"])
def test_origin_requires_manual_recheck_when_archive_changes(monkeypatch, changed):
    h = history()
    if changed == "earlier":
        h[7]["tool_calls"][0]["function"]["filter"] = "GetProduct"
    if changed == "prose":
        h[15]["content"] = "new note"
    if changed == "final":
        h[-1]["content"] = h[-1]["content"].replace("GetProduct", "replacement")
    monkeypatch.setattr(
        m, "context", lambda _: None if changed == "unavailable" else {"decision": 8}
    )
    with pytest.raises(ValueError):
        m.origin(h)

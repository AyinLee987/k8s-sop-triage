"""A neutral and a targeted review get the same interface and blind initial draft."""

import json
import time

import pytest

from scripts import handoff_checkpoint as gate

ITEM = {
    "object": "service",
    "role": "primary",
    "cause": "高峰期间排队",
    "explains": "请求变慢",
}
CHANGE = {"index": 1, "quote": "期间排队", "action": "revise", "basis": "总耗时 220 ms"}


def test_same_form_different_cue():
    assert gate.tools("B") == gate.tools("C") and not gate.tools("A")
    assert gate.REVIEW["B"] != gate.REVIEW["C"]
    assert gate.changes([ITEM], [CHANGE]) == [[1, "cause", 2, 4, "revise"]]


@pytest.mark.parametrize(
    "bad",
    [
        {"index": 0},
        {"index": True},
        {"index": 2},
        {"quote": "慢"},
        {"quote": "无此证据"},
        {"action": "drop"},
        {"basis": " "},
        {"other": "test"},
    ],
)
def test_only_real_references(bad):
    with pytest.raises(ValueError):
        gate.changes([ITEM], [{**CHANGE, **bad}])


def test_ambiguous_quote_and_repeated_refs():
    for item, patch in [
        ({**ITEM, "explains": CHANGE["quote"]}, [CHANGE]),
        (ITEM, [CHANGE, CHANGE]),
        ({**ITEM, "cause": "aaaa"}, [{**CHANGE, "quote": "aaa"}]),
    ]:
        with pytest.raises(ValueError):
            gate.changes([item], patch)


@pytest.mark.parametrize("arm", ["B", "C"])
def test_one_pair(tmp_path, arm):
    (tmp_path / "opened").write_text(str(time.time()))

    def send(name, items):
        return gate.record(tmp_path, arm, name, {"items": items})

    with pytest.raises(ValueError):
        send("revisions", [])
    assert send("draft", [ITEM]) == gate.REVIEW[arm]
    with pytest.raises(ValueError):
        send("draft", [])
    assert json.loads((tmp_path / "draft.json").read_text(encoding="utf8"))[
        "items"
    ] == [ITEM]
    assert send("revisions", [CHANGE]) == gate.FINISH
    with pytest.raises(ValueError):
        send("revisions", [])


def test_budget_and_direct_control(tmp_path):
    for arm, start in [("A", time.time()), ("C", time.time() - 722)]:
        (tmp_path / "opened").write_text(str(start))
        with pytest.raises(ValueError):
            gate.record(tmp_path, arm, "draft", {"items": []})
        assert not (tmp_path / "draft.json").exists()

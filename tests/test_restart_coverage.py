"""Only the latest linked table can describe a restart column."""

from copy import deepcopy

import pytest
from test_table_literals import table
from test_tool_coach_query import _prefix

from triage import restart_coverage as coverage


def page(*rows, path=coverage._FIRST, **change):
    record = table(*rows, **{"header": "NAME  RESTARTS", **change})
    record["result"]["params"]["columns"] = f"NAME:.metadata.name,RESTARTS:{path}"
    return record


@pytest.mark.parametrize("path", [coverage._FIRST, coverage._ALL])
@pytest.mark.parametrize("counts", ["0", "3", "0,3"])
def test_table_scope_depends_on_the_path_not_the_number_of_items(path, counts):
    messages = _prefix([page("private-1 " + counts, "private-2 0", path=path)])
    before = deepcopy(messages)
    rows = coverage.at_decision(messages)
    assert before == messages
    if path == coverage._FIRST and "," in counts:
        assert not rows
        return
    (item,) = rows
    assert item == {
        "turn": 1,
        "issued": 1,
        "visible_from": 2,
        "column": 2,
        "scope": "first" if path == coverage._FIRST else "wildcard",
        "rows": 2,
        "counters": 2 + int("," in counts),
        "nonzero": int("3" in counts),
    }
    text = coverage.describe(item)
    assert "private" not in text + repr(rows)
    assert ("第 1 项" in text) == (path == coverage._FIRST)


@pytest.mark.parametrize(
    "change",
    [
        {"path": ".status.initContainerStatuses[0].restartCount"},
        {"path": ".status.containerStatuses[1].restartCount"},
        {"kind": "deployments"},
        {"namespace": "another"},
        {"header": "RESTARTS NAME"},
        {"count": 2},
        {"notes": ["unexpected"]},
        {"scope": {}},
        {"stderr": "private"},
    ],
)
def test_unsupported_inputs_cannot_add_notes(change):
    assert not coverage.at_decision(_prefix([page("private-1 0", **change)]))


@pytest.mark.parametrize("damage", ["id", "status", "body", "extra", "echo", "reply_tool"])
def test_receipt_conflicts_withdraw_hint(damage):
    history = _prefix([page("private-1 0")])
    reply = history[-1]
    if damage == "id":
        reply["tool_call_id"] = "other"
    if damage == "status":
        reply["status"] = "error"
    if damage == "body":
        reply["content"] = reply["content"][:-4]
    if damage == "extra":
        reply["images"] = ["private"]
    if damage == "echo":
        reply["content"] = reply["content"].replace("[0]", "[*]", 1)
    if damage == "reply_tool":
        reply["name"] = "other"
    assert not coverage.at_decision(history)


def test_batch_reversal_does_not_transfer_a_count_or_older_evidence():
    a = page("private-1 0")
    b = page("private-2 1,2", path=coverage._ALL)
    history = _prefix([a], [a, b])
    history[-2:] = reversed(history[-2:])
    assert [(r["issued"], r["nonzero"]) for r in coverage.at_decision(history)] == [(2, 0), (3, 2)]
    assert not coverage.at_decision(history + [{"role": "assistant", "content": "done"}])

"""Transitions count actual public decisions, never duplicated future branches."""

import csv
from collections import Counter
from pathlib import Path

import pytest

from scripts import p0_rpc_transitions as audit


@pytest.mark.parametrize(
    ("states", "event"),
    [
        ("0001", "reintroduced"),
        ("0100", "removed_old"),
        ("0101", "still_extra"),
        ("1000", "passive_match"),
        ("1001", "add_at_exclusion"),
        ("1010", "still_missing"),
        ("1011", "restored"),
        ("1101", "late"),
        ("1110", "new_omission"),
    ],
)
def test_direction_and_timing_are_not_interchangeable(states, event):
    assert audit.transition(*("BR" if b == "1" else "B" for b in states))["R"] == event


def test_new_information_may_not_reopen_a_ruled_out_possibility_in_this_lab():
    with pytest.raises(ValueError, match="expanded"):
        audit.transition("B", "B", "BR", "BR")


def test_repeated_parent_and_history_are_checked(monkeypatch):
    monkeypatch.setattr(audit, "compatible", lambda obs, cards, reads: {"H"})
    initial = {0: {"keep": "H", "lead": "H", "action": "stop"}}

    def path(read, answer):
        return (
            0,
            {
                "initial": {},
                "menus": ["callbacks", "direct", "peak"],
                "history": [{"keep": "H", "lead": "H", "read": read, "value": 1}],
                "submitted": {"keep": answer, "lead": "H"},
            },
        )

    data = [({}, {"peak": 1, "callbacks": 1})]
    cases = [path("peak", "H"), path("callbacks", "HR")]
    rows = audit.nodes(data, initial, cases)
    assert [row["group"] for row in rows] == ["root", "after_stop", "after_stop"]
    assert rows[1]["R"] == "reintroduced"
    assert rows[0]["submitted"] and rows[0]["keep"] == "H"
    with pytest.raises(ValueError, match="prefix"):
        audit.nodes(data, initial, [*cases, path("peak", "HR")])


def test_public_table_preserves_each_edge_and_agrees_with_original_terminal_results():
    docs = Path(__file__).resolve().parents[1] / "docs"

    def read(name):
        with (docs / name).open(encoding="utf8", newline="") as f:
            return list(csv.DictReader(f))

    rows = read("P0_QUERY_TRANSITIONS.csv")
    terminal = read("P0_QUERY_BUDGET.csv")
    assert len(terminal) == 117
    assert Counter(r["depth"] for r in rows) == {"0": 36, "1": 108, "2": 58}
    index = {(r["sample"], r["first"], r["second"]): r for r in rows}
    assert len(index) == len(rows)
    for (sample, first, second), r in index.items():
        if first:
            parent = index[sample, first if second else "", ""]
            assert audit.transition(
                parent["allowed"], parent["keep"], r["allowed"], r["keep"]
            ) == {c: r[c] for c in "BHQR"}
    assert len([r for r in rows if r["submitted"] == "True"]) == 117
    for final in terminal:
        key = (
            final["sample"],
            final["first"] if final["first"] != "stop" else "",
            final["second"],
        )
        r = index[key]
        assert r["submitted"] == "True" and r["allowed"] == final["available"]
        assert r["keep"] == final["keep"] and r["lead"] == final["lead"]
    assert [
        (r["sample"], r["group"], r["R"]) for r in rows if r["keep"] != r["allowed"]
    ] == [("5", "after_stop", "reintroduced"), ("26", "other_first", "late")]

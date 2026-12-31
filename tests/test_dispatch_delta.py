import json
from copy import deepcopy

import pytest

from triage.dispatch_delta import compare


def entry(service, mechanism="network", action="dispatch", page=0):
    return {"service": service, "mechanism": mechanism, "action": action, "page": page}


def test_match_original_line_by_service_and_report_both_discrepancies():
    before = [
        entry("a"),
        entry("b", "unknown", "watch"),
        entry("c"),
        entry("d"),
        entry("e"),
        entry("f"),
    ]
    after = [
        entry("d", "cpu"),
        entry("e", page=42),
        entry("b"),
        entry("c", "unknown", "watch"),
        entry("g"),
    ]
    retract = [5, 4, 2]
    saved = deepcopy((before, after, retract))
    result = compare(before, after, retract)
    assert (before, after, retract) == saved
    assert json.loads(json.dumps(result)) == {
        "expected": [1, 3, 4, 6],
        "missing": [1, 3, 6],
        "spurious": [2, 5],
        "changes": [
            {"line": 1, "service": "a", "kind": "removed", "next_line": None},
            {"line": 3, "service": "c", "kind": "demoted", "next_line": 4},
            {"line": 4, "service": "d", "kind": "replaced", "next_line": 1},
            {"line": 6, "service": "f", "kind": "removed", "next_line": None},
        ],
    }


def test_empty_lists_new_dispatch_and_removed_watch_need_no_withdrawal():
    clean = {"expected": [], "missing": [], "spurious": [], "changes": []}
    assert compare([], [], []) == clean
    assert compare([], [entry("a")], []) == clean
    assert compare([entry("a", "other", "watch")], [], []) == clean


def test_registered_withdrawal_is_a_change_even_without_discrepancies():
    result = compare([entry("a"), entry("b")], [entry("a", "app")], [2, 1])
    assert result["expected"] == [1, 2]
    assert result["missing"] == result["spurious"] == []


@pytest.mark.parametrize(
    "entries",
    [
        None,
        (),
        [None],
        [{}],
        [dict(entry("a"), extra=True)],
        [entry("a"), entry("a", "app", "watch")],
        [entry("")],
        [entry(" a")],
        [entry([])],
        [entry("a", "unknown")],
        [entry("a", "bad")],
        [entry("a", action="hold")],
        [entry("a", page=True)],
        [entry("a", page=-1)],
        [entry("a", page=1.0)],
    ],
)
def test_invalid_rows_on_either_side(entries):
    with pytest.raises(ValueError):
        compare(entries, [], [])
    with pytest.raises(ValueError):
        compare([], entries, [])


@pytest.mark.parametrize(
    "retract", [None, (), [True], [0], [-1], [2], [1, 1], ["1"], [1.0], [[]]]
)
def test_invalid_or_duplicate_retraction(retract):
    with pytest.raises(ValueError):
        compare([entry("a")], [entry("a"), entry("b")], retract)

"""Ablation can remove, move or reveal a check without changing a single submitted word."""

import json
from copy import deepcopy

import pytest
from test_catalog_answer import live, route
from test_decision_scope import _card, _page, _scenario
from test_decision_series import EXACT, _pending, root
from test_decision_shipper import _answer, _history
from test_decision_shipper import _page as shipper_page
from test_decision_shipper import _row as batch
from test_drift_answer_evidence import _rows
from test_log_funnel import POD
from test_tool_followup_log import example

from scripts import drift_followup_masks as masks


def _compare(history, group, control=None):
    original = deepcopy(history)
    result = masks.compare(history, group, control)
    assert original == history
    text = json.dumps(result)
    for word in ("private", "frontend", "payment", POD, "tool_call_id", "log-shipper", "metadata"):
        assert word not in text
    return result["effects"]


def test_two_witnesses_survive_single_masks_but_not_joint_removal():
    witness = _page(*_card())
    h = _rows(True, _page(_card()[1]), witness, witness)
    (row,) = _compare(h, [2, 3])
    assert row["kind"] == "scope_conflict" and row["without"] == "absent" and row["only"] == "same"
    assert row["first_support"] == {"original": {"turn": 3, "pages": [2]}, "without": None}
    assert [p["without"] for p in row["pages"]] == ["new_source", "same"]
    (row,) = _compare(h, [2], [1])
    assert row["without"] == "new_source" and row["control"] == "same"
    assert row["first_support"]["without"] == {"turn": 4, "pages": [3]}


def test_a_duplicate_footnote_is_not_the_primary_check():
    h = _history(shipper_page(batch(1)), shipper_page(batch(1), batch(2)), batch=2)
    (row,) = _compare([*h, _answer()], [1, 2])
    assert row["sources"] == [2] and row["overlaps"] == [1]
    assert row["pages"] == [
        {"issued": 1, "without": "other_overlap", "only": "absent"},
        {"issued": 2, "without": "absent", "only": "other_overlap"},
    ]


def test_repeated_display_can_take_over_without_combining_two_pages():
    repeated = shipper_page(batch(1), batch(2))
    h = _history(repeated, repeated, batch=2)
    (row,) = _compare([*h, _answer()], [1])
    assert row["without"] == "new_source" and row["only"] == "other_overlap"
    assert row["first_support"] == {
        "original": {"turn": 2, "pages": [1]},
        "without": {"turn": 2, "pages": [2]},
    }
    (both,) = _compare([*h, _answer()], [1, 2])
    assert both["without"] == "absent" and both["only"] == "same"


def test_removing_a_conflict_can_reveal_a_new_check():
    h = _history(shipper_page(batch(1), batch(2)), shipper_page(batch(1), batch(3)), batch=2)
    (row,) = _compare([*h, _answer()], [1])
    assert row["without"] == row["only"] == "added"
    assert row["first_support"]["original"] is None
    assert row["first_support"]["without"]["pages"] == [2]
    assert _compare([*h, _answer()], [1, 2]) == []


def test_one_field_and_span_can_need_two_independent_checks():
    h, report = _scenario(True)
    report["not_causes"] = [{"object": POD, "why": "CPU 正常，日志无错误"}]
    h = [*h, {"role": "assistant", "content": json.dumps(report, ensure_ascii=False)}]
    checks = [r for r in _compare(h, [1]) if r["channel"] == "exclusion"]
    assert {r["kind"] for r in checks} == {"partial_display", "visible_pair"}
    assert all(r["span"] == [7, 12] and r["without"] == "absent" for r in checks)


def test_preamble_location_and_report_arithmetic_have_different_dependencies():
    (row,) = _compare([*live(), route()], [1, 2, 3])
    assert row["line"] == 2 and row["field"] == "preamble" and row["without"] == "absent"
    h = example()["messages"][:-1] + [_pending(root(explains=EXACT))]
    (row,) = _compare(h, [2], [1])
    assert row["kind"] == "median_conflict" and row["without"] == row["only"] == row["control"] == "same"


@pytest.mark.parametrize("group,control", [([], None), ([1], [1]), ([3], None), ([1, 1], None), ([1], [])])
def test_invalid_masks_are_not_a_disappearing_finding(group, control):
    with pytest.raises(ValueError):
        masks.compare(_rows(), group, control)

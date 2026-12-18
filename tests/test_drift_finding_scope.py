"""Keep investigations with questions separate from locally testable draft faults."""

from argparse import Namespace

import pytest
from test_drift_answer_evidence import _rows

from scripts import decision_drift as cli
from scripts import drift_error_scope as audit
from triage import decision_drift as drift


def _case(*events):
    return {"events": [{"turn": turn, "issued": n, "kind": kind} for turn, n, kind in events], "syntax": []}


def test_report_can_raise_a_scope_question_without_establishing_a_failure(monkeypatch):
    rows = _rows()
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [(None, rows)])
    packet = cli.collect(Namespace(stdin=False, verify=True))
    (record,) = packet["records"]
    assert packet["finding_scope"] == {
        "changed_first_turn_runs": 1,
        "local": {"runs": 0, "actions": 0, "turns": 0},
        "review": {"runs": 1, "actions": 1, "turns": 1},
    }
    assert audit._review_split(record) == {"local_turns": [], "review_turns": [2]}
    assert "1 处判断需要复核" in cli.render(packet)
    assert "问题动作" not in cli.render(packet)
    truncated = cli.collect(Namespace(stdin=False, verify=True, through_turn=1))
    assert "finding_scope" not in truncated and "待复核" not in cli.render(truncated)


def test_shared_turn_and_shared_run_count_once_in_each_applicable_series():
    both = _case((3, None, "scope_conflict"), (3, None, "median_conflict"))
    parallel = _case(
        (2, 1, "empty_by_construction"), (2, 2, "empty_by_construction"), (3, None, "scope_conflict")
    )
    assert cli._finding_summary([parallel, _case(), both])["finding_scope"] == {
        "local": {"turns": 2, "runs": 2, "actions": 3},
        "review": {"turns": 2, "runs": 2, "actions": 2},
        "changed_first_turn_runs": 0,
    }
    assert audit._review_split(both) == {"local_turns": [3], "review_turns": [3]}
    assert not drift.locally_checkable({"kind": "future_check"})
    assert not cli._finding_summary([_case((3, None, "median_conflict"))])


def test_same_request_two_parameter_problems_stay_one_action():
    report = _case((3, None, "scope_conflict"))
    row = {"turn": 1, "issued": 1, "stage": "draft"}
    report.update(
        column_checks=[{**row, "kind": "invalid_column_path"}],
        selector_checks=[{**row, "kind": "invalid_field_selector", "selector": "literal_null"}],
    )
    single = cli._finding_summary([report])["finding_scope"]
    assert single["local"] == {"turns": 1, "runs": 1, "actions": 1}
    assert audit._review_split(report) == {"local_turns": [1], "review_turns": [3]}


def test_retrospective_overlap_is_per_run_and_uses_receipt_turn_in_each_layer():
    def item(*actions):
        report = _case(*actions)
        errors = [
            {
                "turn": 1,
                "issued": 1,
                "visible_from": 2,
                "category": "time",
                "original": False,
                "layer": "client",
            }
        ]
        return {
            "decisions": 3,
            "queries": 0,
            "logs": 1,
            "calls": 1,
            "errors": errors,
            "time_drafts": [],
            "issue_turns": sorted({a[0] for a in actions}),
            **audit._review_split(report),
        }

    rows = {
        "question_only": item((2, None, "scope_conflict")),
        "both": item((2, None, "scope_conflict"), (2, None, "median_conflict")),
        "no_question": item((3, None, "median_conflict")),
    }
    result = audit.summarize(rows)
    assert result["by_layer"]["all"]["issue_overlap"] == 2
    assert result["local_scope"] == {
        "turns": 2,
        "runs": 2,
        "overlap": {"all": 1, "client": 1, "body": 0, "original": 0},
    }
    rows["both"]["local_turns"].append(1)
    with pytest.raises(ValueError):
        audit.summarize(rows)
